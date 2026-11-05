import unittest
from uuid import uuid4
from unittest.mock import patch

from fastapi import HTTPException, Response
from sqlalchemy import create_engine, event, select
from sqlalchemy.orm import Session
from starlette.requests import Request

from app.api.encounters import create_encounter, get_encounter, list_patient_encounters, update_encounter
from app.api.uploads import create_upload, list_encounter_uploads
from app.core.authz import AuthenticatedUser
from app.db.base import Base
from app.models import AuthSession, DischargeSummary, Encounter, Patient, Tenant, TenantMembership, UploadObject, User
from app.schemas.auth import UploadCreateRequest
from app.schemas.encounters import EncounterCreate, EncounterUpdate
from app.services.storage import UploadGrant


class EncounterWorkflowTests(unittest.TestCase):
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

    def workspace(self, db: Session, name: str = "Hospital"):
        tenant = Tenant(name=name, status="active")
        user = User(username=name.lower(), email=f"{name.lower()}@example.invalid", status="active", email_verified=True)
        db.add_all([tenant, user])
        db.flush()
        db.add(TenantMembership(tenant_id=tenant.id, user_id=user.id, role="doctor", status="active"))
        patient = Patient(
            tenant_id=tenant.id, owner_user_id=user.id, patient_code=f"PT-{uuid4().hex[:10].upper()}",
            name="Synthetic Patient", phone="+919876543210",
        )
        db.add(patient)
        db.commit()
        return tenant, user, patient, AuthenticatedUser(user, AuthSession(user_id=user.id, token_hash="x" * 64), False)

    def request(self):
        return Request({
            "type": "http", "asgi": {"version": "3.0"}, "http_version": "1.1",
            "method": "POST", "scheme": "http", "path": "/upload", "raw_path": b"/upload",
            "query_string": b"", "root_path": "", "headers": [(b"origin", b"http://localhost:3000")],
            "client": ("testclient", 50000), "server": ("testserver", 80),
        })

    def test_create_two_encounters_and_resume_updated_draft(self) -> None:
        with Session(self.engine) as db:
            tenant, user, patient, identity = self.workspace(db)
            payload = EncounterCreate(
                patient_id=patient.id, template_type="medicine",
                clinical_notes=None, department="Cardiology",
            )
            first = create_encounter(payload, identity, db)
            second = create_encounter(payload, identity, db)

            self.assertNotEqual(first.id, second.id)
            self.assertEqual(first.patient.id, patient.id)
            self.assertIsNotNone(first.summary)
            self.assertEqual(len(list_patient_encounters(patient.id, identity, db)), 2)

            update = update_encounter(
                first.id,
                EncounterUpdate(template_type="surgical", clinical_notes="Updated notes"),
                identity, db,
            )
            self.assertEqual(update.summary.template_type, "surgical")
            self.assertEqual(update.summary.clinical_notes, "Updated notes")
            reopened = get_encounter(first.id, identity, db)
            self.assertEqual(reopened.summary.clinical_notes, "Updated notes")

    def test_one_summary_per_encounter_and_tenant_isolation(self) -> None:
        with Session(self.engine) as db:
            tenant, user, patient, identity = self.workspace(db)
            encounter = Encounter(
                tenant_id=tenant.id, patient_id=patient.id, encounter_number="ENC-TEST-1",
                created_by_user_id=user.id,
            )
            summary = DischargeSummary(
                tenant_id=tenant.id, patient_id=patient.id, encounter_id=encounter.id,
                template_type="standard", created_by_user_id=user.id, updated_by_user_id=user.id,
            )
            encounter.summary = summary
            db.add(encounter)
            db.commit()

            self.assertEqual(db.scalar(select(DischargeSummary).where(DischargeSummary.encounter_id == encounter.id)).id, summary.id)
            outsider_tenant, outsider_user, outsider_patient, outsider_identity = self.workspace(db, "Other Hospital")
            with self.assertRaises(HTTPException) as caught:
                get_encounter(encounter.id, outsider_identity, db)
            self.assertEqual(caught.exception.status_code, 404)

    def test_encounter_creation_is_tenant_scoped_and_uploads_remain_linked(self) -> None:
        with Session(self.engine) as db:
            tenant, user, patient, identity = self.workspace(db)
            encounter = create_encounter(EncounterCreate(patient_id=patient.id), identity, db)
            payload = UploadCreateRequest(
                content_type="application/pdf", size_bytes=12,
                checksum_sha256="A" * 43 + "=", encounter_id=encounter.id,
                original_filename="discharge-note.pdf",
            )
            grant = UploadGrant(
                storage_key=f"quarantine/{tenant.id}/upload", url="https://private.invalid/upload",
                headers={"Content-Type": "application/pdf"},
            )
            with patch("app.api.uploads.PrivateS3Storage") as storage:
                storage.return_value.create_upload_grant.return_value = grant
                created = create_upload(
                    tenant.id, payload, self.request(), Response(), None, identity, db,
                )

            persisted = db.get(UploadObject, created.upload_id)
            self.assertEqual(persisted.encounter_id, encounter.id)
            self.assertEqual(persisted.original_filename, "discharge-note.pdf")
            with Session(self.engine) as fresh_db:
                rows = list_encounter_uploads(tenant.id, encounter.id, identity, fresh_db)
                self.assertEqual(len(rows), 1)
                self.assertEqual(rows[0].original_filename, "discharge-note.pdf")
                self.assertEqual(rows[0].status, "pending_upload")

            outsider_tenant, _outsider, _patient, outsider_identity = self.workspace(db, "Other Hospital")
            with self.assertRaises(HTTPException) as caught:
                list_encounter_uploads(outsider_tenant.id, encounter.id, outsider_identity, db)
            self.assertEqual(caught.exception.status_code, 404)

    def test_suspended_tenant_cannot_create_or_read_encounters(self) -> None:
        with Session(self.engine) as db:
            tenant, _user, patient, identity = self.workspace(db)
            encounter = create_encounter(EncounterCreate(patient_id=patient.id), identity, db)
            tenant.status = "suspended"
            db.commit()
            with self.assertRaises(HTTPException) as read_error:
                get_encounter(encounter.id, identity, db)
            self.assertEqual(read_error.exception.status_code, 403)
            with self.assertRaises(HTTPException) as create_error:
                create_encounter(EncounterCreate(patient_id=patient.id), identity, db)
            self.assertEqual(create_error.exception.status_code, 403)


if __name__ == "__main__":
    unittest.main()
