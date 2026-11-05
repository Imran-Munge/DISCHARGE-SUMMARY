"""Opt-in API/database test for encounter-linked uploads on local PostgreSQL.

Run with RUN_LOCAL_POSTGRES_E2E=1. Presigned S3 grant creation is mocked because
the local environment has no upload bucket configured; no object is uploaded.
Only uniquely named synthetic test rows are cleaned up. Audit rows remain append-only.
"""
import os
import secrets
import unittest
from datetime import datetime, timedelta, timezone
from unittest.mock import patch
from uuid import UUID

from fastapi.testclient import TestClient
from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from app.core.authz import token_digest
from app.core.config import settings
from app.db.session import engine
from app.main import app
from app.models import AuthSession, DischargeSummary, Encounter, Patient, PlatformAdmin, Tenant, TenantMembership, UploadObject, User
from app.services.storage import UploadGrant


@unittest.skipUnless(os.getenv("RUN_LOCAL_POSTGRES_E2E") == "1", "requires explicit opt-in to local PostgreSQL")
class SummaryUploadPostgresTests(unittest.TestCase):
    def setUp(self):
        self.suffix = secrets.token_hex(5)
        self.tenant_id = None
        self.user_id = None
        self.admin_session_id = None
        with Session(engine) as db:
            owner = db.scalar(
                select(User)
                .join(PlatformAdmin, PlatformAdmin.user_id == User.id)
                .where(PlatformAdmin.revoked_at.is_(None), User.email == settings.PLATFORM_ADMIN_EMAIL.lower(), User.status == "active")
            )
            if owner is None:
                self.skipTest("No active configured platform admin exists in local PostgreSQL")
            token = secrets.token_urlsafe(48)
            admin_session = AuthSession(
                user_id=owner.id,
                token_hash=token_digest(token),
                expires_at=datetime.now(timezone.utc) + timedelta(minutes=10),
            )
            db.add(admin_session)
            db.commit()
            self.admin_session_id = admin_session.id
            self.admin_token = token
        self.admin_client = TestClient(app)
        self.hospital_client = TestClient(app)
        self.admin_client.cookies.set(settings.AUTH_COOKIE_NAME, self.admin_token)

    def tearDown(self):
        try:
            with Session(engine) as db:
                if self.tenant_id:
                    db.execute(delete(UploadObject).where(UploadObject.tenant_id == self.tenant_id))
                    db.execute(delete(DischargeSummary).where(DischargeSummary.tenant_id == self.tenant_id))
                    db.execute(delete(Encounter).where(Encounter.tenant_id == self.tenant_id))
                    db.execute(delete(Patient).where(Patient.tenant_id == self.tenant_id))
                    db.execute(delete(TenantMembership).where(TenantMembership.tenant_id == self.tenant_id))
                    db.execute(delete(Tenant).where(Tenant.id == self.tenant_id))
                if self.user_id:
                    db.execute(delete(AuthSession).where(AuthSession.user_id == self.user_id))
                    db.execute(delete(User).where(User.id == self.user_id))
                if self.admin_session_id:
                    db.execute(delete(AuthSession).where(AuthSession.id == self.admin_session_id))
                db.commit()
        finally:
            self.admin_client.close()
            self.hospital_client.close()

    def test_patient_encounter_upload_refs_persist_after_fresh_session(self):
        username = f"summary-upload-{self.suffix}"
        password = f"Upload-Test-{self.suffix}-Pass!"
        created = self.admin_client.post(
            "/v1/tenants",
            json={"name": f"Summary Upload Test {self.suffix}", "username": username, "password": password},
            headers={"Origin": "http://localhost:3000"},
        )
        self.assertEqual(created.status_code, 201, created.text)
        self.tenant_id = UUID(created.json()["tenant_id"])
        with Session(engine) as db:
            self.user_id = db.scalar(select(User.id).where(User.username == username))

        login = self.hospital_client.post(
            "/v1/auth/password/login",
            json={"username": username, "password": password},
            headers={"Origin": "http://localhost:3000"},
        )
        self.assertEqual(login.status_code, 200, login.text)

        patient_response = self.hospital_client.post(
            "/v1/patients",
            json={"name": "Synthetic Upload Patient", "phone": "+919876543210"},
            headers={"Origin": "http://localhost:3000"},
        )
        self.assertEqual(patient_response.status_code, 201, patient_response.text)
        patient_id = UUID(patient_response.json()["id"])
        encounter_response = self.hospital_client.post(
            "/v1/encounters",
            json={"patient_id": str(patient_id), "template_type": "standard"},
            headers={"Origin": "http://localhost:3000"},
        )
        self.assertEqual(encounter_response.status_code, 201, encounter_response.text)
        encounter_id = UUID(encounter_response.json()["id"])

        second_encounter = self.hospital_client.post(
            "/v1/encounters",
            json={"patient_id": str(patient_id), "template_type": "medicine"},
            headers={"Origin": "http://localhost:3000"},
        )
        self.assertEqual(second_encounter.status_code, 201, second_encounter.text)
        second_encounter_id = UUID(second_encounter.json()["id"])
        self.assertNotEqual(encounter_id, second_encounter_id)

        checksum = "AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA="
        with patch("app.api.uploads.PrivateS3Storage") as storage:
            storage.return_value.create_upload_grant.return_value = UploadGrant(
                storage_key=f"quarantine/{self.tenant_id}/test-upload",
                url="https://private-upload.invalid/presigned",
                headers={"Content-Type": "application/pdf", "x-amz-checksum-sha256": checksum},
            )
            upload_response = self.hospital_client.post(
                f"/v1/tenants/{self.tenant_id}/uploads",
                json={
                    "content_type": "application/pdf",
                    "size_bytes": 12,
                    "checksum_sha256": checksum,
                    "encounter_id": str(encounter_id),
                    "original_filename": "synthetic-discharge.pdf",
                },
                headers={"Origin": "http://localhost:3000"},
            )
        self.assertEqual(upload_response.status_code, 201, upload_response.text)
        upload_id = UUID(upload_response.json()["upload_id"])

        refreshed_list = self.hospital_client.get(
            f"/v1/tenants/{self.tenant_id}/uploads?encounter_id={encounter_id}"
        )
        self.assertEqual(refreshed_list.status_code, 200, refreshed_list.text)
        self.assertEqual(len(refreshed_list.json()), 1)
        self.assertEqual(refreshed_list.json()[0]["upload_id"], str(upload_id))
        self.assertEqual(refreshed_list.json()[0]["status"], "pending_upload")

        with Session(engine) as fresh_db:
            persisted = fresh_db.get(UploadObject, upload_id)
            self.assertEqual(persisted.encounter_id, encounter_id)
            self.assertEqual(persisted.original_filename, "synthetic-discharge.pdf")
            self.assertEqual(fresh_db.get(Encounter, encounter_id).patient_id, patient_id)
            self.assertIsNotNone(fresh_db.scalar(select(DischargeSummary).where(DischargeSummary.encounter_id == encounter_id)))
            self.assertIsNotNone(fresh_db.scalar(select(DischargeSummary).where(DischargeSummary.encounter_id == second_encounter_id)))


if __name__ == "__main__":
    unittest.main()
