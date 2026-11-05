import unittest

from fastapi import HTTPException
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, event
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from app.core.authz import AuthenticatedUser, get_authenticated_user
from app.db.base import Base
from app.db.dependencies import get_db
from app.main import app
from app.models import AuthSession, PlatformAdmin, Tenant, TenantMembership, User


class WorkspaceUserDirectoryTests(unittest.TestCase):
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
        self.admin = User(email="owner@example.invalid", status="active", email_verified=True)
        self.user = User(
            email="doctor@example.com",
            username="dr.jones",
            status="active",
            email_verified=True,
            password_hash="must-not-be-returned",
        )
        self.username_only = User(
            username="citycare.hospital",
            status="active",
            email_verified=True,
            password_hash="must-not-be-returned",
        )
        self.invited = User(
            email="invited@example.com",
            username="new.staff",
            status="invited",
            email_verified=False,
        )
        self.hospital_a = Tenant(name="City Hospital", status="active", timezone="Asia/Kolkata")
        self.hospital_b = Tenant(name="Riverside Clinic", status="suspended", timezone="Asia/Kolkata")
        self.db.add_all([self.admin, self.user, self.username_only, self.invited, self.hospital_a, self.hospital_b])
        self.db.flush()
        self.db.add_all([
            PlatformAdmin(user_id=self.admin.id),
            TenantMembership(tenant_id=self.hospital_a.id, user_id=self.user.id, role="doctor", status="active"),
            TenantMembership(tenant_id=self.hospital_b.id, user_id=self.user.id, role="medical_staff", status="suspended"),
            TenantMembership(tenant_id=self.hospital_a.id, user_id=self.invited.id, role="hospital_admin", status="invited"),
            TenantMembership(tenant_id=self.hospital_a.id, user_id=self.username_only.id, role="hospital_admin", status="active"),
        ])
        self.db.commit()
        self.identity = AuthenticatedUser(
            self.admin,
            AuthSession(user_id=self.admin.id, token_hash="a" * 64),
            True,
        )

        def db_dependency():
            yield self.db

        def identity_dependency():
            if self.identity is None:
                raise HTTPException(status_code=401, detail="Authentication required")
            return self.identity

        self._old_overrides = app.dependency_overrides.copy()
        app.dependency_overrides[get_db] = db_dependency
        app.dependency_overrides[get_authenticated_user] = identity_dependency
        self.client = TestClient(app)

    def tearDown(self):
        app.dependency_overrides.clear()
        app.dependency_overrides.update(self._old_overrides)
        self.db.close()
        Base.metadata.drop_all(self.engine)
        self.engine.dispose()

    def test_directory_returns_real_emails_and_every_membership_without_secrets(self):
        response = self.client.get("/v1/admin/users/workspace-directory")
        self.assertEqual(response.status_code, 200)
        body = response.json()
        self.assertEqual(body["total"], 3)
        doctor = next(item for item in body["items"] if item["email"] == "doctor@example.com")
        self.assertEqual(len(doctor["memberships"]), 2)
        self.assertEqual(
            {item["hospital_name"] for item in doctor["memberships"]},
            {"City Hospital", "Riverside Clinic"},
        )
        suspended = next(item for item in doctor["memberships"] if item["hospital_name"] == "Riverside Clinic")
        self.assertEqual(suspended["workspace_status"], "suspended")
        self.assertNotIn("password_hash", doctor)
        self.assertNotIn("phone", doctor)
        self.assertNotIn("token", str(body).lower())
        username_only = next(item for item in body["items"] if item["username"] == "citycare.hospital")
        self.assertIsNone(username_only["email"])
        self.assertNotIn("password_hash", username_only)
        self.assertEqual(body["summary"]["total_users"], 3)
        self.assertEqual(body["summary"]["doctors"], 1)
        self.assertEqual(body["summary"]["medical_staff"], 1)
        self.assertEqual(body["summary"]["hospital_admins"], 2)
        self.assertEqual(response.headers["cache-control"], "no-store")

    def test_search_and_filters_operate_on_database_records(self):
        by_email = self.client.get("/v1/admin/users/workspace-directory?search=doctor%40example.com")
        self.assertEqual(by_email.status_code, 200)
        self.assertEqual(by_email.json()["total"], 1)

        by_role = self.client.get("/v1/admin/users/workspace-directory?role=hospital_admin")
        self.assertEqual(by_role.status_code, 200)
        self.assertEqual(by_role.json()["total"], 2)
        self.assertEqual({item["username"] for item in by_role.json()["items"]}, {"new.staff", "citycare.hospital"})

        by_workspace = self.client.get("/v1/admin/users/workspace-directory?workspace_status=suspended")
        self.assertEqual(by_workspace.status_code, 200)
        self.assertEqual(by_workspace.json()["total"], 1)

        by_tenant = self.client.get(
            f"/v1/admin/users/workspace-directory?tenant_id={self.hospital_b.id}"
        )
        self.assertEqual(by_tenant.status_code, 200)
        self.assertEqual(by_tenant.json()["total"], 1)

    def test_pagination_and_invalid_filters(self):
        first = self.client.get("/v1/admin/users/workspace-directory?page=1&page_size=1")
        second = self.client.get("/v1/admin/users/workspace-directory?page=2&page_size=1")
        self.assertEqual(first.status_code, 200)
        self.assertEqual(second.status_code, 200)
        self.assertEqual(first.json()["total"], 3)
        self.assertEqual(len(first.json()["items"]), 1)
        self.assertEqual(len(second.json()["items"]), 1)
        self.assertNotEqual(first.json()["items"][0]["user_id"], second.json()["items"][0]["user_id"])
        self.assertEqual(self.client.get("/v1/admin/users/workspace-directory?page=0").status_code, 422)
        self.assertEqual(self.client.get("/v1/admin/users/workspace-directory?role=owner").status_code, 422)

    def test_non_platform_admin_and_unauthenticated_requests_are_rejected(self):
        self.identity = AuthenticatedUser(
            self.user,
            AuthSession(user_id=self.user.id, token_hash="b" * 64),
            False,
        )
        self.assertEqual(self.client.get("/v1/admin/users/workspace-directory").status_code, 403)
        self.identity = None
        self.assertEqual(self.client.get("/v1/admin/users/workspace-directory").status_code, 401)


if __name__ == "__main__":
    unittest.main()
