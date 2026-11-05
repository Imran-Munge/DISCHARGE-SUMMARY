import unittest
from uuid import uuid4

from fastapi import HTTPException
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, event, select
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from app.core.authz import AuthenticatedUser
from app.db.base import Base
from app.db.dependencies import get_db
from app.main import app
from app.models import AuditEvent, AuthSession, Patient, PlatformAdmin, Tenant, TenantMembership, User


class TenantStatusApiTests(unittest.TestCase):
    def setUp(self):
        self.engine = create_engine(
            "sqlite://",
            connect_args={"check_same_thread": False},
            poolclass=StaticPool,
        )

        @event.listens_for(self.engine, "connect")
        def enable_foreign_keys(connection, _record):
            cursor = connection.cursor()
            cursor.execute("PRAGMA foreign_keys=ON")
            cursor.close()

        Base.metadata.create_all(self.engine)
        self.db = Session(self.engine)
        self.owner = User(email="owner@example.invalid", status="active", email_verified=True)
        self.hospital_user = User(username="hospital.admin", password_hash="hash", status="active", email_verified=True)
        self.staff_user = User(email="doctor@example.invalid", status="active", email_verified=True)
        self.medical_staff_user = User(email="staff@example.invalid", status="active", email_verified=True)
        self.tenant = Tenant(name="Lifecycle Hospital", status="active", timezone="Asia/Kolkata")
        self.other_user = User(username="other.admin", password_hash="hash", status="active", email_verified=True)
        self.other_tenant = Tenant(name="Other Hospital", status="active", timezone="Asia/Kolkata")
        self.db.add_all([self.owner, self.hospital_user, self.staff_user, self.medical_staff_user, self.tenant, self.other_user, self.other_tenant])
        self.db.flush()
        self.db.add_all([
            PlatformAdmin(user_id=self.owner.id),
            TenantMembership(tenant_id=self.tenant.id, user_id=self.hospital_user.id, role="hospital_admin", status="active"),
            TenantMembership(tenant_id=self.tenant.id, user_id=self.staff_user.id, role="doctor", status="active"),
            TenantMembership(tenant_id=self.tenant.id, user_id=self.medical_staff_user.id, role="medical_staff", status="active"),
            TenantMembership(tenant_id=self.other_tenant.id, user_id=self.other_user.id, role="hospital_admin", status="active"),
        ])
        self.patient = Patient(
            tenant_id=self.tenant.id,
            owner_user_id=self.hospital_user.id,
            patient_code="PT-LIFECYCLE",
            name="Test Patient",
            phone="+919876543210",
        )
        self.db.add(self.patient)
        self.db.commit()

        self.identity = AuthenticatedUser(self.owner, AuthSession(user_id=self.owner.id, token_hash="a" * 64), True)

        def db_dependency():
            yield self.db

        def identity_dependency():
            if self.identity is None:
                raise HTTPException(status_code=401, detail="Authentication required")
            return self.identity

        self._old_overrides = app.dependency_overrides.copy()
        app.dependency_overrides[get_db] = db_dependency
        from app.core.authz import get_authenticated_user
        app.dependency_overrides[get_authenticated_user] = identity_dependency
        self.client = TestClient(app)

    def tearDown(self):
        app.dependency_overrides.clear()
        app.dependency_overrides.update(self._old_overrides)
        self.db.close()
        Base.metadata.drop_all(self.engine)
        self.engine.dispose()

    def admin_patch(self, tenant_id, status):
        return self.client.patch(
            f"/v1/tenants/{tenant_id}/status",
            json={"status": status},
            headers={"Origin": "http://localhost:3000"},
        )

    def test_status_api_persists_and_blocks_existing_session_then_restores_without_data_loss(self):
        hospital_identity = AuthenticatedUser(
            self.hospital_user,
            AuthSession(user_id=self.hospital_user.id, token_hash="b" * 64),
            False,
        )
        self.identity = hospital_identity
        self.assertEqual(self.client.get("/v1/patients").status_code, 200)

        self.identity = AuthenticatedUser(self.owner, AuthSession(user_id=self.owner.id, token_hash="a" * 64), True)
        suspended = self.admin_patch(self.tenant.id, "suspended")
        self.assertEqual(suspended.status_code, 200)
        self.assertEqual(suspended.json()["status"], "suspended")
        with Session(self.engine) as fresh_db:
            self.assertEqual(fresh_db.get(Tenant, self.tenant.id).status, "suspended")
            self.assertIsNotNone(fresh_db.get(Patient, self.patient.id))
            self.assertEqual(fresh_db.scalar(select(TenantMembership).where(
                TenantMembership.tenant_id == self.tenant.id,
                TenantMembership.user_id == self.hospital_user.id,
            )).status, "active")
            event_row = fresh_db.query(AuditEvent).filter_by(
                action="tenant.suspended", tenant_id=self.tenant.id,
            ).one()
            self.assertEqual(event_row.previous_status, "active")
            self.assertEqual(event_row.new_status, "suspended")

        self.identity = hospital_identity  # Simulates the already-issued session cookie.
        self.assertEqual(self.client.get("/v1/patients").status_code, 403)
        self.assertEqual(self.client.get(f"/v1/patients/{self.patient.id}").status_code, 403)

        self.identity = AuthenticatedUser(self.owner, AuthSession(user_id=self.owner.id, token_hash="a" * 64), True)
        reactivated = self.admin_patch(self.tenant.id, "active")
        self.assertEqual(reactivated.status_code, 200)
        self.assertEqual(reactivated.json()["status"], "active")
        self.identity = hospital_identity
        self.assertEqual(self.client.get("/v1/patients").status_code, 200)
        with Session(self.engine) as fresh_db:
            self.assertEqual(fresh_db.get(Tenant, self.tenant.id).status, "active")
            self.assertIsNotNone(fresh_db.get(Patient, self.patient.id))

    def test_only_platform_admin_can_change_status_and_unknown_tenant_is_404(self):
        self.identity = None
        self.assertEqual(self.admin_patch(self.tenant.id, "suspended").status_code, 401)

        for user, role in (
            (self.hospital_user, "hospital_admin"),
            (self.staff_user, "doctor"),
            (self.medical_staff_user, "medical_staff"),
        ):
            self.identity = AuthenticatedUser(user, AuthSession(user_id=user.id, token_hash="c" * 64), False)
            response = self.admin_patch(self.tenant.id, "suspended")
            self.assertEqual(response.status_code, 403, role)

        self.identity = AuthenticatedUser(self.owner, AuthSession(user_id=self.owner.id, token_hash="a" * 64), True)
        self.assertEqual(self.admin_patch(uuid4(), "suspended").status_code, 404)
        self.assertEqual(self.admin_patch(self.tenant.id, "pending").status_code, 422)

    def test_browser_patch_preflight_is_allowed_for_frontend_origin(self):
        response = self.client.options(
            f"/v1/tenants/{self.tenant.id}/status",
            headers={
                "Origin": "http://localhost:3000",
                "Access-Control-Request-Method": "PATCH",
                "Access-Control-Request-Headers": "content-type",
            },
        )
        self.assertEqual(response.status_code, 200)
        self.assertIn("PATCH", response.headers.get("access-control-allow-methods", ""))
        self.assertEqual(response.headers.get("access-control-allow-origin"), "http://localhost:3000")

    def test_document_content_put_preflight_is_allowed_for_frontend_origin(self):
        response = self.client.options(
            f"/v1/tenants/{self.tenant.id}/uploads/{uuid4()}/content",
            headers={
                "Origin": "http://localhost:3000",
                "Access-Control-Request-Method": "PUT",
                "Access-Control-Request-Headers": "content-type",
            },
        )
        self.assertEqual(response.status_code, 200)
        self.assertIn("PUT", response.headers.get("access-control-allow-methods", ""))
        self.assertEqual(response.headers.get("access-control-allow-origin"), "http://localhost:3000")

    def test_other_active_hospital_remains_accessible(self):
        self.identity = AuthenticatedUser(self.owner, AuthSession(user_id=self.owner.id, token_hash="a" * 64), True)
        self.assertEqual(self.admin_patch(self.tenant.id, "suspended").status_code, 200)
        other_identity = AuthenticatedUser(self.other_user, AuthSession(user_id=self.other_user.id, token_hash="d" * 64), False)
        self.identity = other_identity
        self.assertEqual(self.client.get("/v1/patients").status_code, 200)
        self.assertEqual(self.client.get(f"/v1/patients/{self.patient.id}").status_code, 404)


if __name__ == "__main__":
    unittest.main()
