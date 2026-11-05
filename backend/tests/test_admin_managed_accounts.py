import unittest
from uuid import uuid4

from fastapi import HTTPException, Response
from starlette.requests import Request
from sqlalchemy import create_engine, event
from sqlalchemy.orm import Session

from app.api.users import assign_user, create_user
from app.core.authz import AuthenticatedUser
from app.db.base import Base
from app.models import AuthSession, HospitalProfile, Patient, PlatformAdmin, Tenant, TenantMembership, User
from app.schemas.auth import AdminUserAssignRequest, AdminUserCreateRequest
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
                    email="doctor@example.com",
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


    def test_existing_pending_account_and_its_records_move_into_shared_hospital(self):
        with Session(self.engine) as db:
            owner = User(email="owner@example.invalid", status="active")
            old_tenant = Tenant(name="Old Personal Workspace", status="active")
            target_tenant = Tenant(name="Shared Hospital", status="active")
            db.add_all([owner, old_tenant, target_tenant])
            db.flush()
            db.add(PlatformAdmin(user_id=owner.id))
            staff = User(
                username="dr.old",
                email="old.doctor@example.com",
                phone="+919876543211",
                password_hash="already-hashed-password",
                status="invited",
                email_verified=False,
                email_verification_hash="old-code-hash",
            )
            db.add(staff)
            db.flush()
            old_membership = TenantMembership(
                tenant_id=old_tenant.id,
                user_id=staff.id,
                role="doctor",
                status="invited",
            )
            patient = Patient(
                tenant_id=old_tenant.id,
                owner_user_id=staff.id,
                patient_code=f"PT-{uuid4().hex[:10].upper()}",
                name="Existing Patient",
                phone="+919876543210",
            )
            db.add_all([old_membership, patient])
            db.commit()

            identity = AuthenticatedUser(owner, AuthSession(user_id=owner.id, token_hash="x" * 64), True)
            request = Request({
                "type": "http", "asgi": {"version": "3.0"}, "http_version": "1.1",
                "method": "POST", "scheme": "http", "path": f"/v1/admin/users/{staff.id}/assign",
                "raw_path": b"/v1/admin/users/assign", "query_string": b"", "root_path": "",
                "headers": [(b"x-request-id", b"test-request")],
                "client": ("testclient", 50000), "server": ("testserver", 80),
            })
            result = assign_user(
                staff.id,
                AdminUserAssignRequest(tenant_id=target_tenant.id, role="doctor"),
                request,
                None,
                identity,
                db,
            )

            db.refresh(staff)
            db.refresh(old_membership)
            db.refresh(patient)
            new_membership = db.query(TenantMembership).filter_by(user_id=staff.id, tenant_id=target_tenant.id).one()
            self.assertEqual(result.tenant_id, target_tenant.id)
            self.assertEqual(staff.status, "active")
            self.assertTrue(staff.email_verified)
            self.assertIsNone(staff.email_verification_hash)
            self.assertEqual(old_membership.status, "suspended")
            self.assertEqual(new_membership.status, "active")
            self.assertEqual(patient.tenant_id, target_tenant.id)


if __name__ == "__main__":
    unittest.main()
