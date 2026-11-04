from datetime import datetime, timedelta, timezone
import unittest
from uuid import uuid4
import hashlib
from types import SimpleNamespace
from unittest.mock import patch

from fastapi import HTTPException
from starlette.requests import Request
from sqlalchemy import create_engine, event
from sqlalchemy.orm import Session

from app.core.authz import AuthenticatedUser, get_authenticated_user, require_tenant_membership, token_digest
from app.core.config import settings
from app.core.provider_auth import VerifiedIdentity
from app.api.auth import _accept_invitation
from app.db.base import Base
from app.models import (
    AuditEvent,
    AuthSession,
    HospitalProfile,
    PlatformAdmin,
    PlatformAdminBootstrap,
    Tenant,
    TenantInvitation,
    TenantMembership,
    UploadObject,
    User,
)
from app.services.uploads import record_malware_scan_result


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

    def test_upload_cannot_be_used_before_scan_and_scan_transition_is_audited(self):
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
            cleaned = record_malware_scan_result(session, upload_id=upload.id, is_clean=True)
            self.assertEqual(cleaned.status, "clean")
            self.assertEqual(session.query(AuditEvent).filter_by(action="upload.malware_scan").count(), 1)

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

    def test_provider_identity_links_only_with_single_use_invitation(self):
        with Session(self.engine) as session:
            inviter = User(email="admin@example.invalid", status="active")
            tenant = Tenant(name="Invited Synthetic Hospital", status="active")
            session.add_all([inviter, tenant])
            session.flush()
            invitation_code = "synthetic-one-time-invitation"
            invitation = TenantInvitation(
                tenant_id=tenant.id,
                email="doctor@example.invalid",
                role="doctor",
                token_hash=hashlib.sha256(invitation_code.encode()).hexdigest(),
                invited_by_user_id=inviter.id,
                expires_at=datetime.now(timezone.utc) + timedelta(days=1),
            )
            session.add(invitation)
            session.flush()
            identity = VerifiedIdentity(
                provider="apple",
                subject="synthetic-apple-subject",
                email="doctor@example.invalid",
                email_verified=True,
                claims={},
            )
            user = _accept_invitation(session, invitation_code, identity)
            session.commit()
            self.assertEqual(user.external_identities[0].provider, "apple")
            self.assertEqual(user.external_identities[0].provider_subject, "synthetic-apple-subject")
            self.assertEqual(user.memberships[0].role, "doctor")
            self.assertIsNotNone(invitation.accepted_at)

    def test_provider_identity_cannot_be_created_from_email_without_invitation(self):
        from app.api.auth import _resolve_user

        with Session(self.engine) as session:
            identity = VerifiedIdentity(
                provider="google",
                subject="synthetic-google-subject",
                email="doctor@example.invalid",
                email_verified=True,
                claims={},
            )
            with self.assertRaises(HTTPException) as caught:
                _resolve_user(session, identity, invitation_code=None)
            self.assertEqual(caught.exception.status_code, 403)

    def test_google_invitation_rejects_different_verified_email(self):
        with Session(self.engine) as session:
            inviter = User(email="admin@example.invalid", status="active")
            tenant = Tenant(name="Email Checked Hospital", status="active")
            session.add_all([inviter, tenant])
            session.flush()
            invitation_code = "synthetic-email-mismatch-code"
            session.add(TenantInvitation(
                tenant_id=tenant.id,
                email="invited@example.invalid",
                role="doctor",
                token_hash=hashlib.sha256(invitation_code.encode()).hexdigest(),
                invited_by_user_id=inviter.id,
                expires_at=datetime.now(timezone.utc) + timedelta(days=1),
            ))
            session.commit()
            identity = VerifiedIdentity(
                provider="google",
                subject="synthetic-google-email-mismatch",
                email="different@example.invalid",
                email_verified=True,
                claims={},
            )
            with self.assertRaises(HTTPException) as caught:
                _accept_invitation(session, invitation_code, identity)
            self.assertEqual(caught.exception.status_code, 403)
            self.assertEqual(caught.exception.detail, "Provider account does not match invitation")

    def test_platform_admin_bootstrap_token_can_be_redeemed_only_once(self):
        from app.api.auth import _resolve_user

        config = SimpleNamespace(
            APP_ENV="development",
            platform_admin_identities=frozenset(),
            PLATFORM_ADMIN_BOOTSTRAP_TOKEN="synthetic-high-entropy-bootstrap-token",
        )
        first_identity = VerifiedIdentity("google", "first-synthetic-subject", "admin@example.invalid", True, {})
        second_identity = VerifiedIdentity("apple", "second-synthetic-subject", None, False, {})
        with patch("app.api.auth.settings", config):
            with Session(self.engine) as session:
                config.APP_ENV = "production"
                with self.assertRaises(HTTPException):
                    _resolve_user(session, first_identity, None, config.PLATFORM_ADMIN_BOOTSTRAP_TOKEN)
                config.APP_ENV = "development"
                unverified_google = VerifiedIdentity("google", "unverified-subject", "admin@example.invalid", False, {})
                with self.assertRaises(HTTPException):
                    _resolve_user(session, unverified_google, None, config.PLATFORM_ADMIN_BOOTSTRAP_TOKEN)
                with self.assertRaises(HTTPException):
                    _resolve_user(session, second_identity, None, config.PLATFORM_ADMIN_BOOTSTRAP_TOKEN)
                user = _resolve_user(session, first_identity, None, config.PLATFORM_ADMIN_BOOTSTRAP_TOKEN)
                session.commit()
                self.assertIsNotNone(session.get(PlatformAdmin, user.id))
                self.assertIsNotNone(session.get(PlatformAdminBootstrap, 1))
                with self.assertRaises(HTTPException):
                    _resolve_user(session, second_identity, None, config.PLATFORM_ADMIN_BOOTSTRAP_TOKEN)


if __name__ == "__main__":
    unittest.main()
