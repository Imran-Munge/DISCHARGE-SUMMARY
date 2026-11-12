"""Opt-in lifecycle check against the configured local PostgreSQL database.

Run with RUN_LOCAL_POSTGRES_E2E=1. The test creates uniquely named workspaces and
deletes only those test rows in tearDown. Immutable audit events remain as an
append-only record of this test. No existing hospital or patient data is touched.
"""
import os
import secrets
import unittest
from datetime import datetime, timedelta, timezone
from uuid import UUID

from fastapi.testclient import TestClient
from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from app.core.authz import token_digest
from app.core.config import settings
from app.db.dependencies import get_db
from app.db.session import engine
from app.main import app
from app.models import AuthSession, AuditEvent, Patient, PlatformAdmin, Tenant, TenantMembership, User


@unittest.skipUnless(os.getenv("RUN_LOCAL_POSTGRES_E2E") == "1", "requires explicit opt-in to local PostgreSQL")
class TenantStatusPostgresE2ETests(unittest.TestCase):
    def setUp(self):
        self.suffix = secrets.token_hex(5)
        self.usernames = [f"status-a-{self.suffix}", f"status-b-{self.suffix}"]
        self.tenant_ids = []
        self.user_ids = []

        def db_override():
            with Session(engine) as session:
                yield session

        self.old_overrides = app.dependency_overrides.copy()
        app.dependency_overrides[get_db] = db_override
        self.admin_client = TestClient(app)
        self.hospital_a = TestClient(app)
        self.hospital_b = TestClient(app)

        with Session(engine) as db:
            admin = db.scalar(
                select(User)
                .join(PlatformAdmin, PlatformAdmin.user_id == User.id)
                .where(
                    PlatformAdmin.revoked_at.is_(None),
                    User.email == settings.PLATFORM_ADMIN_EMAIL.lower(),
                    User.status == "active",
                )
            )
            if admin is None:
                self.skipTest("No active configured platform admin exists in local PostgreSQL")
            self.admin_id = admin.id
            self.admin_token = secrets.token_urlsafe(48)
            admin_session = AuthSession(
                user_id=admin.id,
                token_hash=token_digest(self.admin_token),
                expires_at=datetime.now(timezone.utc) + timedelta(minutes=10),
            )
            db.add(admin_session)
            db.commit()
            self.admin_session_id = admin_session.id
        self.admin_client.cookies.set(settings.AUTH_COOKIE_NAME, self.admin_token)

    def tearDown(self):
        try:
            with Session(engine) as db:
                if self.tenant_ids:
                    related_user_ids = list(db.scalars(select(TenantMembership.user_id).where(
                        TenantMembership.tenant_id.in_(self.tenant_ids),
                    )).all())
                    db.execute(delete(Patient).where(Patient.tenant_id.in_(self.tenant_ids)))
                    db.execute(delete(TenantMembership).where(TenantMembership.tenant_id.in_(self.tenant_ids)))
                    db.execute(delete(Tenant).where(Tenant.id.in_(self.tenant_ids)))
                    self.user_ids.extend(user_id for user_id in related_user_ids if user_id not in self.user_ids)
                if self.user_ids:
                    db.execute(delete(AuthSession).where(AuthSession.user_id.in_(self.user_ids)))
                    db.execute(delete(TenantMembership).where(TenantMembership.user_id.in_(self.user_ids)))
                    db.execute(delete(User).where(User.id.in_(self.user_ids)))
                if getattr(self, "admin_session_id", None):
                    db.execute(delete(AuthSession).where(AuthSession.id == self.admin_session_id))
                db.commit()
        finally:
            app.dependency_overrides.clear()
            app.dependency_overrides.update(self.old_overrides)
            self.admin_client.close()
            self.hospital_a.close()
            self.hospital_b.close()
            engine.dispose()

    def create_hospital(self, index):
        name = f"Lifecycle Test Hospital {index}-{self.suffix}"
        username = self.usernames[index - 1]
        password = f"Lifecycle-Test-{self.suffix}-{index}!"
        response = self.admin_client.post(
            "/v1/tenants",
            json={"name": name, "username": username, "password": password, "timezone": "Asia/Kolkata"},
            headers={"Origin": "http://localhost:3000"},
        )
        self.assertEqual(response.status_code, 201, response.text)
        tenant_id = UUID(response.json()["tenant_id"])
        self.tenant_ids.append(tenant_id)
        with Session(engine) as db:
            tenant = db.get(Tenant, tenant_id)
            user = db.scalar(select(User).where(User.username == username))
            membership = db.scalar(select(TenantMembership).where(TenantMembership.user_id == user.id))
            self.user_ids.append(user.id)
            self.assertEqual(tenant.status, "active")
            self.assertEqual(membership.role, "hospital_admin")
            self.assertEqual(membership.status, "active")
            self.assertEqual(membership.tenant_id, tenant.id)
        client = self.hospital_a if index == 1 else self.hospital_b
        login = client.post(
            "/v1/auth/password/login",
            json={"username": username, "password": password},
            headers={"Origin": "http://localhost:3000"},
        )
        self.assertEqual(login.status_code, 200, login.text)
        return tenant_id, client

    def test_create_login_suspend_existing_session_reactivate_and_audit(self):
        tenant_a, client_a = self.create_hospital(1)
        tenant_b, client_b = self.create_hospital(2)
        patient = client_a.post(
            "/v1/patients",
            json={"name": "Lifecycle Test Patient", "phone": "+919876543210"},
            headers={"Origin": "http://localhost:3000"},
        )
        self.assertEqual(patient.status_code, 201, patient.text)
        patient_id = patient.json()["id"]
        self.assertEqual(client_a.get("/v1/patients").status_code, 200)
        self.assertEqual(client_b.get("/v1/patients").status_code, 200)

        suspended = self.admin_client.patch(
            f"/v1/tenants/{tenant_a}/status", json={"status": "suspended"},
            headers={"Origin": "http://localhost:3000"},
        )
        self.assertEqual(suspended.status_code, 200, suspended.text)
        self.assertEqual(suspended.json()["status"], "suspended")
        with Session(engine) as db:
            self.assertEqual(db.get(Tenant, tenant_a).status, "suspended")
            self.assertIsNotNone(db.get(Patient, patient_id))
            self.assertTrue(db.scalar(select(TenantMembership.id).where(TenantMembership.tenant_id == tenant_a)))
            suspended_event = db.scalar(select(AuditEvent).where(
                AuditEvent.tenant_id == tenant_a,
                AuditEvent.action == "tenant.suspended",
            ))
            self.assertEqual(suspended_event.actor_user_id, self.admin_id)
            self.assertEqual(suspended_event.previous_status, "active")
            self.assertEqual(suspended_event.new_status, "suspended")
        self.assertEqual(client_a.get("/v1/patients").status_code, 403)
        self.assertEqual(client_a.get(f"/v1/patients/{patient_id}").status_code, 403)
        with TestClient(app) as unauthenticated_client:
            failed_login = unauthenticated_client.post(
                "/v1/auth/password/login",
                json={"username": self.usernames[0], "password": f"Lifecycle-Test-{self.suffix}-1!"},
                headers={"Origin": "http://localhost:3000"},
            )
        self.assertEqual(failed_login.status_code, 401)
        self.assertEqual(client_b.get("/v1/patients").status_code, 200)

        reactivated = self.admin_client.patch(
            f"/v1/tenants/{tenant_a}/status", json={"status": "active"},
            headers={"Origin": "http://localhost:3000"},
        )
        self.assertEqual(reactivated.status_code, 200, reactivated.text)
        self.assertEqual(reactivated.json()["status"], "active")
        self.assertEqual(client_a.get("/v1/patients").status_code, 200)
        with Session(engine) as db:
            self.assertEqual(db.get(Tenant, tenant_a).status, "active")
            self.assertIsNotNone(db.get(Patient, patient_id))
            self.assertEqual(db.scalar(select(TenantMembership).where(
                TenantMembership.tenant_id == tenant_a,
                TenantMembership.user_id == self.user_ids[0],
            )).status, "active")
            restored_event = db.scalar(select(AuditEvent).where(
                AuditEvent.tenant_id == tenant_a,
                AuditEvent.action == "tenant.reactivated",
            ))
            self.assertEqual(restored_event.previous_status, "suspended")
            self.assertEqual(restored_event.new_status, "active")


if __name__ == "__main__":
    unittest.main()
