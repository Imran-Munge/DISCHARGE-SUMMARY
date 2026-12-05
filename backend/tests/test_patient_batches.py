import unittest
from unittest.mock import patch
from uuid import uuid4

from fastapi import HTTPException
from pydantic import ValidationError
from sqlalchemy import create_engine, event, func, select
from sqlalchemy.orm import Session
from starlette.requests import Request
from starlette.responses import Response

from app.api.batches import (
    create_patient_batch,
    get_patient_batch,
    list_patient_batches,
)
from app.api.encounters import create_encounter
from app.api.patients import archive_patient
from app.api.uploads import create_upload
from app.core.authz import AuthenticatedUser
from app.db.base import Base
from app.models import (
    AuthSession,
    DischargeSummary,
    Encounter,
    Patient,
    PatientBatch,
    PatientBatchItem,
    Tenant,
    TenantMembership,
    UploadObject,
    User,
)
from app.schemas.auth import UploadCreateRequest
from app.schemas.batches import BatchPatientSelection, PatientBatchCreateRequest
from app.schemas.encounters import EncounterCreate


class PatientBatchTests(unittest.TestCase):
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

    def workspace(self, db, name="Hospital", role="doctor"):
        tenant = Tenant(name=name, status="active")
        user = User(
            username=name.lower(),
            email=f"{name.lower()}@example.invalid",
            status="active",
            email_verified=True,
        )
        db.add_all([tenant, user])
        db.flush()
        db.add(
            TenantMembership(
                tenant_id=tenant.id,
                user_id=user.id,
                role=role,
                status="active",
            )
        )
        patient = Patient(
            tenant_id=tenant.id,
            owner_user_id=user.id,
            patient_code=f"PT-{uuid4().hex[:10].upper()}",
            name=f"{name} Patient",
            phone="+919876543210",
        )
        db.add(patient)
        db.commit()
        db.info["tenant_id"] = tenant.id
        identity = AuthenticatedUser(
            user,
            AuthSession(user_id=user.id, token_hash="x" * 64),
            False,
        )
        return tenant, user, patient, identity

    def request(self):
        return Request({
            "type": "http",
            "asgi": {"version": "3.0"},
            "http_version": "1.1",
            "method": "POST",
            "scheme": "http",
            "path": "/v1/batches",
            "raw_path": b"/v1/batches",
            "query_string": b"",
            "root_path": "",
            "headers": [(b"x-request-id", b"batch-test")],
            "client": ("test", 1),
            "server": ("test", 80),
        })

    def create_batch(self, db, identity, selections):
        payload = PatientBatchCreateRequest(patients=selections)
        return create_patient_batch(payload, self.request(), None, identity, db)

    def test_creates_new_encounter_and_draft_summary_when_patient_has_no_active_encounter(self):
        with Session(self.engine) as db:
            tenant, _user, patient, identity = self.workspace(db, role="medical_staff")

            result = self.create_batch(
                db,
                identity,
                [BatchPatientSelection(patient_id=patient.id)],
            )

            self.assertEqual(result.status, "created")
            self.assertEqual(result.patient_count, 1)
            self.assertEqual(result.items[0].patient.id, patient.id)
            self.assertTrue(result.items[0].encounter_created)
            self.assertEqual(result.items[0].status, "selected")

            encounter = db.get(Encounter, result.items[0].encounter.id)
            self.assertIsNotNone(encounter)
            self.assertEqual(encounter.tenant_id, tenant.id)
            self.assertEqual(encounter.patient_id, patient.id)
            self.assertEqual(encounter.status, "draft")
            summary = db.scalar(
                select(DischargeSummary).where(
                    DischargeSummary.tenant_id == tenant.id,
                    DischargeSummary.encounter_id == encounter.id,
                )
            )
            self.assertIsNotNone(summary)
            self.assertEqual(summary.status, "draft")

    def test_existing_active_encounter_requires_explicit_selection_then_is_reused(self):
        with Session(self.engine) as db:
            _tenant, _user, patient, identity = self.workspace(db)
            encounter_response = create_encounter(
                EncounterCreate(patient_id=patient.id),
                identity,
                db,
            )

            with self.assertRaises(HTTPException) as missing_selection:
                self.create_batch(
                    db,
                    identity,
                    [BatchPatientSelection(patient_id=patient.id)],
                )
            self.assertEqual(missing_selection.exception.status_code, 409)
            self.assertEqual(
                missing_selection.exception.detail["code"],
                "ACTIVE_ENCOUNTER_SELECTION_REQUIRED",
            )
            self.assertEqual(
                db.scalar(select(func.count()).select_from(PatientBatch)),
                0,
            )

            result = self.create_batch(
                db,
                identity,
                [
                    BatchPatientSelection(
                        patient_id=patient.id,
                        encounter_id=encounter_response.id,
                    )
                ],
            )
            self.assertEqual(result.items[0].encounter.id, encounter_response.id)
            self.assertFalse(result.items[0].encounter_created)

            with self.assertRaises(HTTPException) as duplicate_batch:
                self.create_batch(
                    db,
                    identity,
                    [
                        BatchPatientSelection(
                            patient_id=patient.id,
                            encounter_id=encounter_response.id,
                        )
                    ],
                )
            self.assertEqual(duplicate_batch.exception.status_code, 409)

    def test_batch_accepts_five_patients_and_rejects_six_or_duplicate_ids(self):
        with Session(self.engine) as db:
            tenant, user, first_patient, identity = self.workspace(db)
            patients = [first_patient]
            for index in range(4):
                patient = Patient(
                    tenant_id=tenant.id,
                    owner_user_id=user.id,
                    patient_code=f"PT-{uuid4().hex[:10].upper()}",
                    name=f"Patient {index + 2}",
                    phone=f"+9198765432{index:02d}",
                )
                db.add(patient)
                patients.append(patient)
            db.commit()

            result = self.create_batch(
                db,
                identity,
                [BatchPatientSelection(patient_id=patient.id) for patient in patients],
            )
            self.assertEqual(result.patient_count, 5)

            with self.assertRaises(ValidationError):
                PatientBatchCreateRequest(
                    patients=[
                        BatchPatientSelection(patient_id=uuid4())
                        for _ in range(6)
                    ]
                )
            with self.assertRaises(ValidationError):
                PatientBatchCreateRequest(
                    patients=[
                        BatchPatientSelection(patient_id=first_patient.id),
                        BatchPatientSelection(patient_id=first_patient.id),
                    ]
                )

    def test_cross_tenant_patient_and_encounter_are_not_accessible(self):
        with Session(self.engine) as db:
            tenant_a, _user_a, patient_a, identity_a = self.workspace(db, "First")
            tenant_b, _user_b, patient_b, identity_b = self.workspace(db, "Second")

            with self.assertRaises(HTTPException) as patient_error:
                self.create_batch(
                    db,
                    identity_b,
                    [BatchPatientSelection(patient_id=patient_a.id)],
                )
            self.assertEqual(patient_error.exception.status_code, 404)

            db.info["tenant_id"] = tenant_a.id
            encounter_a = create_encounter(
                EncounterCreate(patient_id=patient_a.id),
                identity_a,
                db,
            )
            db.info["tenant_id"] = tenant_b.id
            with self.assertRaises(HTTPException) as encounter_error:
                self.create_batch(
                    db,
                    identity_b,
                    [
                        BatchPatientSelection(
                            patient_id=patient_b.id,
                            encounter_id=encounter_a.id,
                        )
                    ],
                )
            self.assertEqual(encounter_error.exception.status_code, 404)
            self.assertEqual(
                db.scalar(
                    select(func.count()).select_from(PatientBatch).where(
                        PatientBatch.tenant_id == tenant_b.id
                    )
                ),
                0,
            )

    def test_archived_patient_and_finalized_encounter_are_rejected(self):
        from datetime import datetime, timezone

        with Session(self.engine) as db:
            _tenant, _user, patient, identity = self.workspace(db)
            patient.archived_at = datetime.now(timezone.utc)
            db.commit()
            with self.assertRaises(HTTPException) as archived_error:
                self.create_batch(
                    db,
                    identity,
                    [BatchPatientSelection(patient_id=patient.id)],
                )
            self.assertEqual(archived_error.exception.status_code, 404)

            patient.archived_at = None
            db.commit()
            encounter_response = create_encounter(
                EncounterCreate(patient_id=patient.id),
                identity,
                db,
            )
            encounter = db.get(Encounter, encounter_response.id)
            for blocked_status in ("in_review", "approved", "finalized"):
                encounter.summary.status = blocked_status
                db.commit()
                with self.assertRaises(HTTPException) as blocked_error:
                    self.create_batch(
                        db,
                        identity,
                        [
                            BatchPatientSelection(
                                patient_id=patient.id,
                                encounter_id=encounter.id,
                            )
                        ],
                    )
                self.assertEqual(blocked_error.exception.status_code, 409)

    def test_patient_cannot_be_archived_while_in_an_active_batch(self):
        with Session(self.engine) as db:
            _tenant, _user, patient, identity = self.workspace(db)
            self.create_batch(
                db,
                identity,
                [BatchPatientSelection(patient_id=patient.id)],
            )
            with self.assertRaises(HTTPException) as blocked:
                archive_patient(patient.id, self.request(), None, identity, db)
            self.assertEqual(blocked.exception.status_code, 409)
            self.assertIsNone(patient.archived_at)

    def test_batch_upload_requires_matching_tenant_batch_item_and_encounter(self):
        with Session(self.engine) as db:
            tenant, _user, patient, identity = self.workspace(db)
            result = self.create_batch(
                db,
                identity,
                [BatchPatientSelection(patient_id=patient.id)],
            )
            item = result.items[0]
            payload = UploadCreateRequest(
                content_type="application/pdf",
                size_bytes=128,
                checksum_sha256="A" * 43 + "=",
                encounter_id=item.encounter.id,
                original_filename="discharge.pdf",
                batch_id=result.id,
                batch_item_id=item.id,
            )
            with patch("app.api.uploads.get_upload_storage"):
                created = create_upload(
                    tenant.id,
                    payload,
                    self.request(),
                    Response(),
                    None,
                    identity,
                    db,
                )
            upload = db.get(UploadObject, created.upload_id)
            self.assertIsNotNone(upload)
            self.assertEqual(upload.tenant_id, tenant.id)
            self.assertEqual(upload.encounter_id, item.encounter.id)

    def test_batch_upload_rejects_item_from_different_encounter(self):
        with Session(self.engine) as db:
            tenant, user, first_patient, identity = self.workspace(db)
            second_patient = Patient(
                tenant_id=tenant.id,
                owner_user_id=user.id,
                patient_code=f"PT-{uuid4().hex[:10].upper()}",
                name="Second Patient",
                phone="+919876543211",
            )
            db.add(second_patient)
            db.commit()
            result = self.create_batch(
                db,
                identity,
                [
                    BatchPatientSelection(patient_id=first_patient.id),
                    BatchPatientSelection(patient_id=second_patient.id),
                ],
            )
            items_by_patient = {item.patient.id: item for item in result.items}
            first_item = items_by_patient[first_patient.id]
            second_item = items_by_patient[second_patient.id]
            payload = UploadCreateRequest(
                content_type="application/pdf",
                size_bytes=128,
                checksum_sha256="B" * 43 + "=",
                encounter_id=second_item.encounter.id,
                original_filename="wrong-patient.pdf",
                batch_id=result.id,
                batch_item_id=first_item.id,
            )
            with patch("app.api.uploads.get_upload_storage"):
                with self.assertRaises(HTTPException) as mismatch:
                    create_upload(
                        tenant.id,
                        payload,
                        self.request(),
                        Response(),
                        None,
                        identity,
                        db,
                    )
            self.assertEqual(mismatch.exception.status_code, 404)
            self.assertEqual(
                db.scalar(select(func.count()).select_from(UploadObject)),
                0,
            )

    def test_list_and_detail_are_tenant_scoped(self):
        with Session(self.engine) as db:
            tenant_a, _user_a, patient_a, identity_a = self.workspace(db, "First")
            tenant_b, _user_b, _patient_b, identity_b = self.workspace(db, "Second")
            db.info["tenant_id"] = tenant_a.id
            result = self.create_batch(
                db,
                identity_a,
                [BatchPatientSelection(patient_id=patient_a.id)],
            )

            self.assertEqual(len(list_patient_batches(20, identity_a, db)), 1)
            self.assertEqual(
                get_patient_batch(result.id, identity_a, db).id,
                result.id,
            )
            db.info["tenant_id"] = tenant_b.id
            self.assertEqual(list_patient_batches(20, identity_b, db), [])
            with self.assertRaises(HTTPException) as not_found:
                get_patient_batch(result.id, identity_b, db)
            self.assertEqual(not_found.exception.status_code, 404)


if __name__ == "__main__":
    unittest.main()
