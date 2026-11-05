import unittest
from uuid import uuid4

from fastapi import HTTPException, Response
from starlette.requests import Request
from sqlalchemy import create_engine, event
from sqlalchemy.orm import Session

from app.api.users import create_user
from app.core.authz import AuthenticatedUser
from app.db.base import Base
from app.models import AuthSession, HospitalProfile, PlatformAdmin, Tenant, TenantMembership, User
from app.schemas.auth import AdminUserCreateRequest
from app.services.passwords import verify_password


class AdminManagedAccountTests(unittest.TestCase):
    def setUp(self):
        self.engine = create_engine("sqlite:///:memory:")

        @event.listens_for(self.engine, "connect")
        def enable_foreign_keys(connection, _record):
            cursor = connection.cursor()
            cursor.execute("PRAGMA foreign_keys=ON")
            cursor.close()

        Base.metadata.create_all(self.engine)

    def tearDown(self):
        Base.metadata.drop_all(self.engine)
        self.engine.dispose()

    def test_admin_creates_active_staff_account_in_shared_hospital_without_exposing_password(self):
        with Session(self.engine) as db:
            owner = User(email="owner@example.invalid", status="active")
            tenant = Tenant(name="Shared Hospital", status="active")
            tenant.hospital_profile = HospitalProfile()
            db.add_all([owner, tenant])
            db.flush()
            db.add(PlatformAdmin(user_id=owner.id))
            db.commit()

            identity = AuthenticatedUser(
                owner,
                AuthSession(user_id=owner.id, token_hash="x" * 64),
                True,
            )
            request = Request({
                "type": "http", "asgi": {"version": "3.0"}, "http_version": "1.1",
                "method": "POST", "scheme": "http", "path": "/v1/admin/users",
                "raw_path": b"/v1/admin/users", "query_string": b"", "root_path": "",
                "headers": [(b"x-request-id", b"test-request")],
                "client": ("testclient", 50000), "server": ("testserver", 80),
            })
            raw_password = "Strong-Initial-Password-123"
            result = create_user(
                AdminUserCreateRequest(
                    tenant_id=tenant.id,
                    username="dr.rahul",
                    password=raw_password,
                    email="doctor@example.invalid",
                    phone="+919876543210",
                    role="doctor",
                ),
                request,
                Response(),
                None,
                identity,
                db,
            )

            user = db.query(User).filter_by(username="dr.rahul").one()
            membership = db.query(TenantMembership).filter_by(user_id=user.id).one()
            self.assertEqual(result.status, "active")
            self.assertTrue(result.email_verified)
            self.assertEqual(result.tenant_id, tenant.id)
            self.assertEqual(membership.tenant_id, tenant.id)
            self.assertEqual(membership.role, "doctor")
            self.assertEqual(membership.status, "active")
            self.assertTrue(verify_password(raw_password, user.password_hash))
            self.assertNotIn("password", result.model_dump())
            self.assertNotIn(raw_password, repr(result))


if __name__ == "__main__":
    unittest.main()
