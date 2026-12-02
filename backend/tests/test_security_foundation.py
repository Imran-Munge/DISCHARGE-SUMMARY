from datetime import datetime, timedelta, timezone
import asyncio
import unittest
from uuid import uuid4
from unittest.mock import patch

from fastapi import HTTPException, Response
from starlette.requests import Request
from sqlalchemy import create_engine, event
from sqlalchemy.orm import Session

from app.core.authz import AuthenticatedUser, get_authenticated_user, require_tenant_membership, token_digest
from app.core.config import settings
from app.main import apply_security_headers
from app.core.provider_auth import VerifiedIdentity
from app.api.auth import _resolve_user, accept_email_invitation
from app.db.base import Base
from app.schemas.auth import InvitationAcceptRequest
from app.services.otp import otp_hash
from app.models import (
    AuditEvent,
    AuthSession,
    HospitalProfile,
    PlatformAdmin,
    Tenant,
    TenantInvitation,
    TenantMembership,
    UploadObject,
    User,
)
from app.services.ai.repository import _get_upload


class SecurityFoundationTests(unittest.TestCase):
    def setUp(self) -> None:
        self.engine = create_engine("sqlite:///:memory:")

        @event.listens_for(self.engine, "connect")
        def enable_foreign_keys(connection, _record) -> None:
            cursor = connection.cursor()
            cursor.execute("PRAGMA foreign_keys=ON")
            cursor.close()

        Base.metadata.create_all(self.engine)

    def tearDown(self) -> None:
        Base.metadata.drop_all(self.engine)
        self.engine.dispose()

    def test_security_headers_are_applied_to_api_responses(self) -> None:
        request = Request({
            "type": "http",
            "asgi": {"version": "3.0"},
            "http_version": "1.1",
            "method": "GET",
            "scheme": "https",
            "path": "/health/live",
            "raw_path": b"/health/live",
            "query_string": b"",
            "root_path": "",
            "headers": [],
            "client": ("testclient", 50000),
            "server": ("testserver", 443),
        })

        async def call_next(_request):
            return Response(status_code=204)

        with patch.object(settings, "APP_ENV", "production"):
            response = asyncio.run(apply_security_headers(request, call_next))

        self.assertEqual(response.headers["X-Content-Type-Options"], "nosniff")
        self.assertEqual(response.headers["X-Frame-Options"], "DENY")
        self.assertIn("frame-ancestors 'none'", response.headers["Content-Security-Policy"])
        self.assertEqual(response.headers["Strict-Transport-Security"], "max-age=31536000")

    def _user_tenant(self, session: Session):
        user = User(email="staff@example.invalid", status="active")
        tenant = Tenant(name="Synthetic Hospital", status="active")
        tenant.hospital_profile = HospitalProfile()
        membership = TenantMembership(user=user, role="medical_staff", status="active")
        tenant.memberships.append(membership)
        session.add(tenant)
        session.commit()
        return user, tenant, membership

    def test_tenant_membership_is_required_and_role_is_enforced(self):
        with Session(self.engine) as session:
            user, tenant, _membership = self._user_tenant(session)
            identity = AuthenticatedUser(user, AuthSession(user_id=user.id, token_hash="x" * 64), False)
            membership = require_tenant_membership(session, identity, tenant.id)
            self.assertEqual(membership.role, "medical_staff")
            with self.assertRaises(HTTPException) as caught:
                require_tenant_membership(session, identity, tenant.id, {"hospital_admin"})
            self.assertEqual(caught.exception.status_code, 403)

    def test_cross_tenant_access_is_denied_even_for_platform_admin(self):
        with Session(self.engine) as session:
            user, _owned_tenant, _membership = self._user_tenant(session)
            other_tenant = Tenant(name="Other Synthetic Hospital", status="active")
            session.add(other_tenant)
            session.flush()
            session.add(PlatformAdmin(user_id=user.id))
            session.commit()
            identity = AuthenticatedUser(user, AuthSession(user_id=user.id, token_hash="x" * 64), True)
            with self.assertRaises(HTTPException) as caught:
                require_tenant_membership(session, identity, other_tenant.id)
            self.assertEqual(caught.exception.status_code, 404)
            self.assertEqual(
                session.query(AuditEvent).filter_by(action="authorization.tenant_access", outcome="denied").count(),
                1,
            )

    def test_audit_event_is_immutable_through_orm(self):
        with Session(self.engine) as session:
            event_row = AuditEvent(
                actor_type="anonymous", action="auth.login", resource_type="authentication", outcome="denied"
            )
            session.add(event_row)
            session.commit()
            event_row.outcome = "success"
            with self.assertRaises(ValueError):
                session.commit()
            session.rollback()
            session.delete(event_row)
            with self.assertRaises(ValueError):
                session.commit()

    def test_quarantined_upload_is_available_when_scanning_explicitly_disabled(self):
        """Quarantined uploads are available for AI when malware scanning is disabled."""
        with Session(self.engine) as session:
            user, tenant, _membership = self._user_tenant(session)
            upload = UploadObject(
                tenant_id=tenant.id,
                uploaded_by_user_id=user.id,
                storage_key=f"quarantine/{tenant.id}/{uuid4()}",
                content_type="application/pdf",
                expected_bytes=12,
                checksum_sha256="a" * 44,
                status="quarantined",
            )
            session.add(upload)
            session.commit()
            with patch.object(settings, "MALWARE_SCANNING_ENABLED", False):
                fetched = _get_upload(session, tenant_id=tenant.id, upload_id=upload.id)
            self.assertIsNotNone(fetched)
            self.assertEqual(fetched.id, upload.id)
            self.assertEqual(fetched.status, "quarantined")

    def test_malware_scanning_defaults_on_and_cannot_be_disabled_in_production(self):
        from pydantic import ValidationError
        from app.core.config import Settings

        self.assertTrue(Settings(_env_file=None).MALWARE_SCANNING_ENABLED)
        with self.assertRaises(ValidationError):
            Settings(_env_file=None, APP_ENV="production", MALWARE_SCANNING_ENABLED=False)
        with self.assertRaises(ValidationError):
            Settings(_env_file=None, PASSWORD_LOGIN_USER_WINDOW_SECONDS=0)

    def test_quarantined_upload_is_not_available_when_scanning_enabled(self):
        """Quarantined uploads are NOT available for AI when malware scanning is enabled."""
        with Session(self.engine) as session:
            user, tenant, _membership = self._user_tenant(session)
            upload = UploadObject(
                tenant_id=tenant.id,
                uploaded_by_user_id=user.id,
                storage_key=f"quarantine/{tenant.id}/{uuid4()}",
                content_type="application/pdf",
                expected_bytes=12,
                checksum_sha256="a" * 44,
                status="quarantined",
            )
            session.add(upload)
            session.commit()
            with patch.object(settings, "MALWARE_SCANNING_ENABLED", True):
                self.assertIsNone(_get_upload(session, tenant_id=tenant.id, upload_id=upload.id))
            self.assertEqual(upload.status, "quarantined")

    def test_user_sessions_store_hashes_and_have_revocation_fields(self):
        with Session(self.engine) as session:
            user = User(status="active")
            session.add(user)
            session.flush()
            auth_session = AuthSession(user_id=user.id, token_hash="f" * 64, expires_at=datetime.now(timezone.utc))
            session.add(auth_session)
            session.commit()
            self.assertEqual(auth_session.token_hash, "f" * 64)
            self.assertIsNone(auth_session.revoked_at)

    def test_revoked_platform_admin_session_does_not_keep_admin_privileges(self):
        with Session(self.engine) as session:
            user = User(status="active")
            session.add(user)
            session.flush()
            session.add(PlatformAdmin(user_id=user.id, revoked_at=datetime.now(timezone.utc)))
            token = "synthetic-session-token"
            session.add(AuthSession(
                user_id=user.id,
                token_hash=token_digest(token),
                expires_at=datetime.now(timezone.utc) + timedelta(hours=1),
            ))
            session.commit()
            scope = {
                "type": "http", "asgi": {"version": "3.0"}, "http_version": "1.1",
                "method": "GET", "scheme": "http", "path": "/", "raw_path": b"/",
                "query_string": b"", "root_path": "", "headers": [
                    (b"cookie", f"{settings.AUTH_COOKIE_NAME}={token}".encode())
                ], "client": ("testclient", 50000), "server": ("testserver", 80),
            }
            authenticated = get_authenticated_user(Request(scope), session)
            self.assertFalse(authenticated.is_platform_admin)

    def test_google_signin_is_reserved_for_the_configured_verified_owner(self):
        identity = VerifiedIdentity(
            provider="google",
            subject="synthetic-owner-subject",
            email="owner@example.invalid",
            email_verified=True,
            claims={},
        )
        with patch("app.api.auth.settings") as configured, patch("app.core.authz.settings") as authz_configured:
            configured.PLATFORM_ADMIN_EMAIL = "owner@example.invalid"
            authz_configured.PLATFORM_ADMIN_EMAIL = "owner@example.invalid"
            authz_configured.AUTH_COOKIE_NAME = settings.AUTH_COOKIE_NAME
            with Session(self.engine) as session:
                user = _resolve_user(session, identity)
                # The admin row must be queryable immediately, before the login flow
                # performs its membership check or commits the session.
                self.assertIsNotNone(session.get(PlatformAdmin, user.id))
                session.commit()
                self.assertEqual(user.email, "owner@example.invalid")
                token = "configured-owner-admin-session"
                session.add(AuthSession(
                    user_id=user.id,
                    token_hash=token_digest(token),
                    expires_at=datetime.now(timezone.utc) + timedelta(hours=1),
                ))
                session.commit()
                scope = {
                    "type": "http", "asgi": {"version": "3.0"}, "http_version": "1.1",
                    "method": "GET", "scheme": "http", "path": "/", "raw_path": b"/",
                    "query_string": b"", "root_path": "", "headers": [
                        (b"cookie", f"{settings.AUTH_COOKIE_NAME}={token}".encode())
                    ], "client": ("testclient", 50000), "server": ("testserver", 80),
                }
                self.assertTrue(get_authenticated_user(Request(scope), session).is_platform_admin)

    def test_active_extra_platform_admin_row_does_not_override_configured_email(self):
        identity = VerifiedIdentity("google", "added-admin-subject", "siketechnologies@gmail.com", True, {})
        with patch("app.api.auth.settings") as configured:
            configured.PLATFORM_ADMIN_EMAIL = "owner@example.invalid"
            with Session(self.engine) as session:
                added_user = User(email="siketechnologies@gmail.com", status="active", email_verified=True)
                session.add(added_user)
                session.flush()
                session.add(PlatformAdmin(user_id=added_user.id))
                session.commit()
                with self.assertRaises(HTTPException) as denied:
                    _resolve_user(session, identity)
                self.assertEqual(denied.exception.status_code, 403)

    def test_unverified_or_non_owner_google_identity_is_rejected(self):
        identities = [
            VerifiedIdentity("google", "wrong-owner", "staff@example.invalid", True, {}),
            VerifiedIdentity("google", "unverified-owner", "owner@example.invalid", False, {}),
            VerifiedIdentity("apple", "apple-owner", "owner@example.invalid", True, {}),
        ]
        with patch("app.api.auth.settings") as configured:
            configured.PLATFORM_ADMIN_EMAIL = "owner@example.invalid"
            with Session(self.engine) as session:
                for identity in identities:
                    with self.assertRaises(HTTPException) as caught:
                        _resolve_user(session, identity)
                    self.assertEqual(caught.exception.status_code, 403)

    def test_invitation_pin_sets_staff_password_and_is_single_use(self):
        with Session(self.engine) as session:
            inviter = User(email="admin@example.com", status="active")
            tenant = Tenant(name="PIN Onboarding Hospital", status="active")
            session.add_all([inviter, tenant])
            session.flush()
            now = datetime.now(timezone.utc)
            invitation = TenantInvitation(
                tenant_id=tenant.id,
                email="doctor@example.com",
                role="doctor",
                token_hash=token_digest("unused-high-entropy-token"),
                setup_pin_hash=otp_hash("123456"),
                setup_pin_expires_at=now + timedelta(minutes=10),
                invited_by_user_id=inviter.id,
                expires_at=now + timedelta(days=7),
            )
            session.add(invitation)
            session.commit()

            scope = {
                "type": "http", "asgi": {"version": "3.0"}, "http_version": "1.1",
                "method": "POST", "scheme": "http", "path": "/v1/auth/invitations/accept",
                "raw_path": b"/v1/auth/invitations/accept", "query_string": b"", "root_path": "",
                "headers": [(b"origin", b"http://localhost:3000")],
                "client": ("testclient", 50000), "server": ("testserver", 80),
            }
            request = Request(scope)
            response = Response()
            result = accept_email_invitation(
                InvitationAcceptRequest(email="doctor@example.com", pin="123456", password="strong-password-123"),
                request,
                response,
                None,
                session,
            )
            self.assertEqual(result.user.email, "doctor@example.com")
            self.assertTrue(response.headers.get("set-cookie"))
            self.assertIsNotNone(invitation.accepted_at)
            self.assertIsNotNone(invitation.setup_pin_consumed_at)
            self.assertEqual(session.query(TenantMembership).filter_by(tenant_id=tenant.id, role="doctor").count(), 1)
            self.assertIsNotNone(session.query(User).filter_by(email="doctor@example.com").one().password_hash)

            with self.assertRaises(HTTPException) as caught:
                accept_email_invitation(
                    InvitationAcceptRequest(email="doctor@example.com", pin="123456", password="strong-password-123"),
                    request,
                    Response(),
                    None,
                    session,
                )
            self.assertEqual(caught.exception.status_code, 401)



if __name__ == "__main__":
    unittest.main()
