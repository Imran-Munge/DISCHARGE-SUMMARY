import unittest
from datetime import datetime, timezone
from uuid import uuid4

from fastapi import HTTPException
from sqlalchemy import create_engine, event, select, func
from sqlalchemy.orm import Session
from starlette.requests import Request

from app.api.encounters import create_encounter
from app.api.patients import archive_patient, list_archived_patients, list_patients, restore_patient
from app.core.authz import AuthenticatedUser
from app.db.base import Base
from app.models import AuditEvent, AuthSession, Encounter, Patient, ProcessingJob, Tenant, TenantMembership, UploadObject, User
from app.schemas.encounters import EncounterCreate


class PatientArchivalTests(unittest.TestCase):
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

    def workspace(self, db, name="Hospital"):
        tenant = Tenant(name=name, status="active")
        user = User(username=name.lower(), email=f"{name.lower()}@example.invalid", status="active", email_verified=True)
        db.add_all([tenant, user])
        db.flush()
        db.add(TenantMembership(tenant_id=tenant.id, user_id=user.id, role="doctor", status="active"))
        patient = Patient(tenant_id=tenant.id, owner_user_id=user.id, patient_code=f"PT-{uuid4().hex[:10].upper()}",
                          name="Synthetic Patient", phone="+919876543210")
        db.add(patient)
        db.commit()
        db.info["tenant_id"] = tenant.id
        identity = AuthenticatedUser(user, AuthSession(user_id=user.id, token_hash="x" * 64), False)
        return tenant, user, patient, identity

    def request(self):
        return Request({
            "type": "http", "asgi": {"version": "3.0"}, "http_version": "1.1",
            "method": "POST", "scheme": "http", "path": "/archive", "raw_path": b"/archive",
            "query_string": b"", "root_path": "", "headers": [(b"x-request-id", b"test-request")],
            "client": ("test", 1), "server": ("test", 80),
        })

    def test_archive_restore_filtering_audit_and_clinical_record_preservation(self):
        with Session(self.engine) as db:
            tenant, user, patient, identity = self.workspace(db)
            encounter = create_encounter(EncounterCreate(patient_id=patient.id), identity, db)
            upload = UploadObject(tenant_id=tenant.id, encounter_id=encounter.id, uploaded_by_user_id=user.id,
                original_filename="retained.pdf", storage_key="private-asset", content_type="application/pdf",
                expected_bytes=10, checksum_sha256="A" * 43 + "=", status="clean")
            db.add(upload)
            db.commit()

            self.assertEqual([row.id for row in list_patients(identity, db)], [patient.id])
            first = archive_patient(patient.id, self.request(), None, identity, db)
            archived_at = first.archived_at
            self.assertIsNotNone(archived_at)
            self.assertEqual(list_patients(identity, db), [])
            self.assertEqual([row.id for row in list_archived_patients(identity, db)], [patient.id])

            # Repeated requests are idempotent and do not create duplicate transition events.
            second = archive_patient(patient.id, self.request(), None, identity, db)
            self.assertEqual(second.archived_at, archived_at)
            restored = restore_patient(patient.id, self.request(), None, identity, db)
            self.assertIsNone(restored.archived_at)
            self.assertEqual([row.id for row in list_patients(identity, db)], [patient.id])
            self.assertEqual(list_archived_patients(identity, db), [])
            restore_patient(patient.id, self.request(), None, identity, db)

            self.assertEqual(db.scalar(select(func.count()).select_from(Encounter).where(Encounter.id == encounter.id)), 1)
            persisted_upload = db.get(UploadObject, upload.id)
            self.assertEqual(persisted_upload.encounter_id, encounter.id)
            self.assertEqual(db.get(Encounter, encounter.id).summary.patient_id, patient.id)
            events = db.scalars(select(AuditEvent).where(AuditEvent.resource_id == patient.id).order_by(AuditEvent.created_at)).all()
            self.assertEqual([row.action for row in events], ["patient.archive", "patient.restore"])
            self.assertTrue(all(row.tenant_id == tenant.id and row.actor_user_id == user.id for row in events))
            self.assertEqual(events[0].new_status, "archived")
            self.assertEqual(events[1].new_status, "active")

    def test_cross_tenant_archive_and_archive_list_are_not_found(self):
        with Session(self.engine) as db:
            _tenant, _user, patient, _identity = self.workspace(db, "First")
            other_tenant, _other_user, _other_patient, other_identity = self.workspace(db, "Second")
            db.info["tenant_id"] = other_tenant.id
            with self.assertRaises(HTTPException) as error:
                archive_patient(patient.id, self.request(), None, other_identity, db)
            self.assertEqual(error.exception.status_code, 404)
            self.assertEqual(list_archived_patients(other_identity, db), [])

    def test_active_processing_job_blocks_archive_and_archived_patient_cannot_start_encounter(self):
        with Session(self.engine) as db:
            tenant, user, patient, identity = self.workspace(db)
            encounter = create_encounter(EncounterCreate(patient_id=patient.id), identity, db)
            db.add(ProcessingJob(tenant_id=tenant.id, encounter_id=encounter.id, job_type="ai_pipeline", status="running"))
            db.commit()
            with self.assertRaises(HTTPException) as busy:
                archive_patient(patient.id, self.request(), None, identity, db)
            self.assertEqual(busy.exception.status_code, 409)
            db.query(ProcessingJob).filter(ProcessingJob.encounter_id == encounter.id).delete()
            patient.archived_at = datetime.now(timezone.utc)
            db.commit()
            with self.assertRaises(HTTPException) as rejected:
                create_encounter(EncounterCreate(patient_id=patient.id), identity, db)
            self.assertEqual(rejected.exception.status_code, 404)


if __name__ == "__main__":
    unittest.main()
