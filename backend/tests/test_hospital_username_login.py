import unittest
from datetime import datetime, timedelta, timezone
from unittest.mock import patch

from fastapi import HTTPException, Response
from starlette.requests import Request
from sqlalchemy import create_engine, event
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session
from pydantic import ValidationError

from app.api.auth import password_login
from app.api.tenants import create_tenant, update_tenant_status, update_workspace_admin_password
from app.core.authz import AuthenticatedUser, require_tenant_membership
from app.db.base import Base
from app.models import AuditEvent, AuthSession, PlatformAdmin, Tenant, TenantMembership, User
from app.schemas.auth import PasswordLoginRequest, TenantCreateRequest, TenantStatusUpdateRequest
from app.api.tenants import WorkspaceAdminPasswordUpdate
from app.services.passwords import verify_password


def make_request(path: str) -> Request:
    return Request({
        "type": "http",
        "asgi": {"version": "3.0"},
        "http_version": "1.1",
        "method": "POST",
        "scheme": "http",
        "path": path,
        "raw_path": path.encode(),
        "query_string": b"",
        "root_path": "",
        "headers": [
            (b"origin", b"http://localhost:3000"),
            (b"x-request-id", b"hospital-login-regression"),
        ],
        "client": ("testclient", 50000),
        "server": ("testserver", 80),
    })


class HospitalUsernameLoginTests(unittest.TestCase):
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

    def test_new_hospital_credentials_can_log_in_immediately(self) -> None:
        with Session(self.engine) as db:
            platform_owner = User(
                email="platform-owner@example.invalid",
                status="active",
                email_verified=True,
            )
            db.add(platform_owner)
            db.flush()
            db.add(PlatformAdmin(user_id=platform_owner.id))
            db.commit()

            admin_identity = AuthenticatedUser(
                user=platform_owner,
                session=AuthSession(user_id=platform_owner.id, token_hash="x" * 64),
                is_platform_admin=True,
            )
            raw_password = "Hospital-Login-Test-2026"

            created = create_tenant(
                TenantCreateRequest(
                    name="Regression Test Hospital",
                    username="Test.Hospital",
                    password=raw_password,
                    timezone="Asia/Kolkata",
                ),
                make_request("/v1/tenants"),
                None,
                admin_identity,
                db,
            )

            self.assertEqual(created.username, "test.hospital")
            hospital_user = db.query(User).filter_by(username="test.hospital").one()
            membership = db.query(TenantMembership).filter_by(
                tenant_id=created.tenant_id,
                user_id=hospital_user.id,
            ).one()

            self.assertEqual(hospital_user.status, "active")
            self.assertTrue(hospital_user.email_verified)
            self.assertTrue(verify_password(raw_password, hospital_user.password_hash))
            self.assertNotEqual(hospital_user.password_hash, raw_password)
            self.assertEqual(membership.role, "hospital_admin")
            self.assertEqual(membership.status, "active")

            response = Response()
            result = password_login(
                PasswordLoginRequest(username=" TEST.HOSPITAL ", password=raw_password),
                make_request("/v1/auth/password/login"),
                response,
                None,
                db,
            )

            self.assertEqual(result.status, "authenticated")
            self.assertEqual(len(result.user.memberships), 1)
            self.assertEqual(result.user.memberships[0].tenant_id, created.tenant_id)
            self.assertEqual(result.user.memberships[0].role, "hospital_admin")
            self.assertIn("discharge_session=", response.headers.get("set-cookie", ""))
            self.assertEqual(db.query(AuthSession).filter_by(user_id=hospital_user.id).count(), 1)

    def test_platform_admin_can_suspend_and_restore_hospital_without_deleting_data(self) -> None:
        with Session(self.engine) as db:
            platform_owner = User(email="platform-owner@example.invalid", status="active", email_verified=True)
            hospital_user = User(username="safe.hospital", password_hash="not-a-real-hash", status="active", email_verified=True)
            tenant = Tenant(name="Safe Hospital", status="active", timezone="Asia/Kolkata")
            db.add_all([platform_owner, hospital_user, tenant])
            db.flush()
            membership = TenantMembership(tenant_id=tenant.id, user_id=hospital_user.id, role="hospital_admin", status="active")
            db.add_all([PlatformAdmin(user_id=platform_owner.id), membership])
            db.commit()

            admin_identity = AuthenticatedUser(
                user=platform_owner,
                session=AuthSession(user_id=platform_owner.id, token_hash="a" * 64),
                is_platform_admin=True,
            )
            hospital_identity = AuthenticatedUser(
                user=hospital_user,
                session=AuthSession(user_id=hospital_user.id, token_hash="h" * 64),
                is_platform_admin=False,
            )
            suspended = update_tenant_status(
                tenant.id,
                TenantStatusUpdateRequest(status="suspended"),
                make_request("/v1/tenants/status"),
                None,
                admin_identity,
                db,
            )
            self.assertEqual(suspended.status, "suspended")
            with Session(self.engine) as fresh_db:
                persisted = fresh_db.get(Tenant, tenant.id)
                self.assertEqual(persisted.status, "suspended")
                self.assertEqual(fresh_db.get(TenantMembership, membership.id).status, "active")
                self.assertIsNotNone(fresh_db.get(User, hospital_user.id))
                suspended_event = fresh_db.query(AuditEvent).filter_by(
                    action="tenant.suspended", resource_id=tenant.id,
                ).one()
                self.assertEqual(suspended_event.actor_user_id, platform_owner.id)
                self.assertEqual(suspended_event.previous_status, "active")
                self.assertEqual(suspended_event.new_status, "suspended")
            with self.assertRaises(HTTPException) as blocked:
                require_tenant_membership(db, hospital_identity, tenant.id)
            self.assertEqual(blocked.exception.status_code, 404)

            restored = update_tenant_status(
                tenant.id,
                TenantStatusUpdateRequest(status="active"),
                make_request("/v1/tenants/status"),
                None,
                admin_identity,
                db,
            )
            self.assertEqual(restored.status, "active")
            self.assertEqual(db.get(TenantMembership, membership.id).status, "active")
            with Session(self.engine) as fresh_db:
                self.assertEqual(fresh_db.get(Tenant, tenant.id).status, "active")
                self.assertIsNotNone(fresh_db.get(TenantMembership, membership.id))
                restored_event = fresh_db.query(AuditEvent).filter_by(
                    action="tenant.reactivated", resource_id=tenant.id,
                ).one()
                self.assertEqual(restored_event.previous_status, "suspended")
                self.assertEqual(restored_event.new_status, "active")
            require_tenant_membership(db, hospital_identity, tenant.id)

    def test_platform_admin_changes_only_selected_workspace_admin_password(self) -> None:
        with Session(self.engine) as db:
            owner = User(email="platform-owner@example.invalid", status="active", email_verified=True)
            target = User(username="target.hospital", password_hash="old-hash", status="active", email_verified=True)
            other = User(username="other.hospital", password_hash="other-hash", status="active", email_verified=True)
            tenant = Tenant(name="Target Hospital", status="active")
            other_tenant = Tenant(name="Other Hospital", status="active")
            db.add_all([owner, target, other, tenant, other_tenant])
            db.flush()
            db.add_all([
                PlatformAdmin(user_id=owner.id),
                TenantMembership(tenant_id=tenant.id, user_id=target.id, role="hospital_admin", status="active"),
                TenantMembership(tenant_id=other_tenant.id, user_id=other.id, role="hospital_admin", status="active"),
                AuthSession(user_id=target.id, token_hash="t" * 64, expires_at=datetime.now(timezone.utc) + timedelta(days=1)),
            ])
            db.commit()
            owner_identity = AuthenticatedUser(owner, AuthSession(user_id=owner.id, token_hash="o" * 64), True)
            target_session = db.query(AuthSession).filter_by(user_id=target.id).one()
            other_hash_before = other.password_hash
            result = update_workspace_admin_password(
                tenant.id, target.id, WorkspaceAdminPasswordUpdate(password="New-Workspace-Pass-2026"),
                make_request("/v1/tenants/password"), None, owner_identity, db,
            )
            self.assertEqual(result.status_code, 204)
            self.assertTrue(verify_password("New-Workspace-Pass-2026", target.password_hash))
            self.assertIsNotNone(target_session.revoked_at)
            self.assertEqual(other.password_hash, other_hash_before)
            event = db.query(AuditEvent).filter_by(action="tenant.admin_password.changed", resource_id=target.id).one()
            self.assertEqual(event.tenant_id, tenant.id)

            login_response = Response()
            logged_in = password_login(
                PasswordLoginRequest(username="target.hospital", password="New-Workspace-Pass-2026"),
                make_request("/v1/auth/password/login"), login_response, None, db,
            )
            self.assertEqual(logged_in.status, "authenticated")
            with self.assertRaises(HTTPException) as old_password:
                password_login(
                    PasswordLoginRequest(username="target.hospital", password="Old-Workspace-Pass-2026"),
                    make_request("/v1/auth/password/login"), Response(), None, db,
                )
            self.assertEqual(old_password.exception.status_code, 401)
            with self.assertRaises(HTTPException) as wrong_workspace:
                update_workspace_admin_password(
                    other_tenant.id, target.id, WorkspaceAdminPasswordUpdate(password="Another-New-Pass-2026"),
                    make_request("/v1/tenants/password"), None, owner_identity, db,
                )
            self.assertEqual(wrong_workspace.exception.status_code, 404)

            non_admin = AuthenticatedUser(target, AuthSession(user_id=target.id, token_hash="n" * 64), False)
            with self.assertRaises(HTTPException) as denied:
                update_workspace_admin_password(
                    tenant.id, target.id, WorkspaceAdminPasswordUpdate(password="Denied-New-Pass-2026"),
                    make_request("/v1/tenants/password"), None, non_admin, db,
                )
            self.assertEqual(denied.exception.status_code, 403)

    def test_workspace_admin_password_rejects_invalid_length(self) -> None:
        with self.assertRaises(ValidationError):
            WorkspaceAdminPasswordUpdate(password="short")
        with self.assertRaises(ValidationError):
            WorkspaceAdminPasswordUpdate(password="x" * 73)

    def test_repeated_status_updates_are_idempotent(self) -> None:
        with Session(self.engine) as db:
            admin = User(email="owner@example.invalid", status="active", email_verified=True)
            tenant = Tenant(name="Idempotent Hospital", status="suspended", timezone="Asia/Kolkata")
            db.add_all([admin, tenant])
            db.flush()
            db.add(PlatformAdmin(user_id=admin.id))
            db.commit()
            identity = AuthenticatedUser(admin, AuthSession(user_id=admin.id, token_hash="c" * 64), True)
            payload = TenantStatusUpdateRequest(status="suspended")

            first = update_tenant_status(tenant.id, payload, make_request("/status"), None, identity, db)
            second = update_tenant_status(tenant.id, payload, make_request("/status"), None, identity, db)

            self.assertEqual(first.status, "suspended")
            self.assertEqual(second.status, "suspended")
            self.assertEqual(db.query(AuditEvent).filter_by(action="tenant.suspended", resource_id=tenant.id).count(), 0)

    def test_status_commit_failure_rolls_back_and_does_not_return_success(self) -> None:
        with Session(self.engine) as db:
            admin = User(email="owner@example.invalid", status="active", email_verified=True)
            tenant = Tenant(name="Failed Update Hospital", status="active", timezone="Asia/Kolkata")
            db.add_all([admin, tenant])
            db.flush()
            db.add(PlatformAdmin(user_id=admin.id))
            db.commit()
            identity = AuthenticatedUser(admin, AuthSession(user_id=admin.id, token_hash="d" * 64), True)

            with patch.object(db, "commit", side_effect=OperationalError("commit", {}, Exception("database unavailable"))):
                with self.assertRaises(HTTPException) as caught:
                    update_tenant_status(
                        tenant.id,
                        TenantStatusUpdateRequest(status="suspended"),
                        make_request("/status"),
                        None,
                        identity,
                        db,
                    )

            self.assertEqual(caught.exception.status_code, 503)
            db.expire_all()
            self.assertEqual(db.get(Tenant, tenant.id).status, "active")
            self.assertEqual(db.query(AuditEvent).filter_by(resource_id=tenant.id).count(), 0)

    def test_non_platform_admin_cannot_change_hospital_status(self) -> None:
        with Session(self.engine) as db:
            user = User(username="hospital.user", status="active", email_verified=True)
            tenant = Tenant(name="Protected Hospital", status="active", timezone="Asia/Kolkata")
            db.add_all([user, tenant])
            db.flush()
            identity = AuthenticatedUser(
                user=user,
                session=AuthSession(user_id=user.id, token_hash="b" * 64),
                is_platform_admin=False,
            )
            with self.assertRaises(HTTPException) as caught:
                update_tenant_status(
                    tenant.id,
                    TenantStatusUpdateRequest(status="suspended"),
                    make_request("/v1/tenants/status"),
                    None,
                    identity,
                    db,
                )
            self.assertEqual(caught.exception.status_code, 403)
            self.assertEqual(db.get(Tenant, tenant.id).status, "active")

    def test_unknown_username_is_rejected(self) -> None:
        with Session(self.engine) as db:
            with patch("app.api.auth._audit_failure"):
                with self.assertRaises(HTTPException) as caught:
                    password_login(
                        PasswordLoginRequest(
                            username="unknown.hospital",
                            password="Hospital-Login-Test-2026",
                        ),
                        make_request("/v1/auth/password/login"),
                        Response(),
                        None,
                        db,
                    )

            self.assertEqual(caught.exception.status_code, 401)

    def test_password_login_is_throttled_by_username(self) -> None:
        with Session(self.engine) as db, \
             patch("app.api.auth.settings.PASSWORD_LOGIN_USER_LIMIT", 2), \
             patch("app.api.auth.settings.PASSWORD_LOGIN_IP_LIMIT", 10):
            payload = PasswordLoginRequest(
                username="unknown.hospital",
                password="Hospital-Login-Test-2026",
            )
            for _ in range(2):
                with self.assertRaises(HTTPException) as caught:
                    password_login(
                        payload,
                        make_request("/v1/auth/password/login"),
                        Response(),
                        None,
                        db,
                    )
                self.assertEqual(caught.exception.status_code, 401)

            with self.assertRaises(HTTPException) as caught:
                password_login(
                    payload,
                    make_request("/v1/auth/password/login"),
                    Response(),
                    None,
                    db,
                )
            self.assertEqual(caught.exception.status_code, 429)


if __name__ == "__main__":
    unittest.main()
