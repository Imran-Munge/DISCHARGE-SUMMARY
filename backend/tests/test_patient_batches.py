import unittest
from datetime import datetime, timezone
from io import BytesIO
from types import SimpleNamespace
from zipfile import ZipFile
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
    download_finalized_batch_pdfs,
    delete_patient_batch,
    get_patient_batch,
    list_patient_batches,
    retry_patient_batch_item,
    start_patient_batch_processing,
)
from app.api.encounters import create_encounter
from app.api.patients import archive_patient
from app.api.uploads import create_upload
from app.core.authz import AuthenticatedUser
from app.db.base import Base
from app.models import (
    AuditEvent,
    AuthSession,
    DischargeSummary,
    DoctorReview,
    DraftVersion,
    Encounter,
    GeneratedPDF,
    GenerationRun,
    Patient,
    PatientBatch,
    PatientBatchItem,
    ProcessingJob,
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

    def test_existing_encounters_are_preserved_and_batch_always_creates_a_new_encounter(self):
        with Session(self.engine) as db:
            tenant, _user, patient, identity = self.workspace(db)
            existing_response = create_encounter(
                EncounterCreate(patient_id=patient.id),
                identity,
                db,
            )
            existing_encounter = db.get(Encounter, existing_response.id)
            existing_summary_id = existing_encounter.summary.id

            result = self.create_batch(
                db,
                identity,
                [BatchPatientSelection(patient_id=patient.id)],
            )

            self.assertEqual(result.patient_count, 1)
            self.assertTrue(result.items[0].encounter_created)
            self.assertNotEqual(result.items[0].encounter.id, existing_response.id)
            self.assertEqual(
                db.scalar(select(func.count()).select_from(Encounter).where(
                    Encounter.tenant_id == tenant.id,
                    Encounter.patient_id == patient.id,
                )),
                2,
            )
            db.refresh(existing_encounter)
            self.assertEqual(existing_encounter.status, "draft")
            self.assertEqual(existing_encounter.summary.id, existing_summary_id)
            self.assertEqual(existing_encounter.summary.status, "draft")

    def test_batch_always_creates_new_encounter_when_existing_summary_is_finalized(self):
        with Session(self.engine) as db:
            _tenant, _user, patient, identity = self.workspace(db)
            existing_response = create_encounter(
                EncounterCreate(patient_id=patient.id),
                identity,
                db,
            )
            existing_encounter = db.get(Encounter, existing_response.id)
            existing_encounter.summary.status = "finalized"
            db.commit()

            result = self.create_batch(
                db,
                identity,
                [BatchPatientSelection(patient_id=patient.id)],
            )

            self.assertTrue(result.items[0].encounter_created)
            self.assertNotEqual(result.items[0].encounter.id, existing_response.id)
            db.refresh(existing_encounter)
            self.assertEqual(existing_encounter.summary.status, "finalized")

    def test_patient_cannot_be_added_to_two_active_batches(self):
        with Session(self.engine) as db:
            _tenant, _user, patient, identity = self.workspace(db)
            first = self.create_batch(
                db,
                identity,
                [BatchPatientSelection(patient_id=patient.id)],
            )
            self.assertEqual(first.status, "created")

            with self.assertRaises(HTTPException) as duplicate:
                self.create_batch(
                    db,
                    identity,
                    [BatchPatientSelection(patient_id=patient.id)],
                )
            self.assertEqual(duplicate.exception.status_code, 409)
            self.assertIn("already included in an active batch", duplicate.exception.detail)
            self.assertEqual(
                db.scalar(select(func.count()).select_from(PatientBatch)),
                1,
            )

    def test_tenant_can_have_three_active_batches_but_not_four(self):
        with Session(self.engine) as db:
            tenant, user, first_patient, identity = self.workspace(db)
            patients = [first_patient]
            for index in range(3):
                patient = Patient(
                    tenant_id=tenant.id,
                    owner_user_id=user.id,
                    patient_code=f"PT-{uuid4().hex[:10].upper()}",
                    name=f"Concurrent Patient {index + 2}",
                    phone=f"+9198765432{index:02d}",
                )
                db.add(patient)
                patients.append(patient)
            db.commit()

            batches = [
                self.create_batch(db, identity, [BatchPatientSelection(patient_id=patient.id)])
                for patient in patients[:3]
            ]
            self.assertEqual(len(batches), 3)
            with self.assertRaises(HTTPException) as blocked:
                self.create_batch(
                    db,
                    identity,
                    [BatchPatientSelection(patient_id=patients[3].id)],
                )
            self.assertEqual(blocked.exception.status_code, 409)
            self.assertIn("at most 3 active batches", blocked.exception.detail)

            db.get(PatientBatch, batches[0].id).status = "completed"
            db.commit()
            replacement = self.create_batch(
                db,
                identity,
                [BatchPatientSelection(patient_id=patients[3].id)],
            )
            self.assertEqual(replacement.status, "created")

    def test_delete_batch_cancels_queued_jobs_and_preserves_patient_encounter(self):
        with Session(self.engine) as db:
            tenant, _user, patient, identity = self.workspace(db)
            created = self.create_batch(
                db,
                identity,
                [BatchPatientSelection(patient_id=patient.id)],
            )
            item = db.get(PatientBatchItem, created.items[0].id)
            encounter_id = item.encounter_id
            job = ProcessingJob(
                tenant_id=tenant.id,
                encounter_id=encounter_id,
                job_type="discharge_summary_generation",
                status="queued",
            )
            db.add(job)
            db.flush()
            item.processing_job_id = job.id
            item.status = "queued"
            db.get(PatientBatch, created.id).status = "queued"
            db.commit()

            response = delete_patient_batch(
                created.id,
                self.request(),
                None,
                identity,
                db,
            )

            self.assertEqual(response.status_code, 204)
            self.assertIsNone(db.get(PatientBatch, created.id))
            self.assertIsNone(db.get(PatientBatchItem, item.id))
            self.assertEqual(db.get(ProcessingJob, job.id).status, "cancelled")
            self.assertIsNotNone(db.get(Encounter, encounter_id))
            self.assertEqual(db.get(Encounter, encounter_id).patient_id, patient.id)

    def test_delete_batch_is_blocked_while_a_patient_job_is_running(self):
        with Session(self.engine) as db:
            tenant, _user, patient, identity = self.workspace(db)
            created = self.create_batch(
                db,
                identity,
                [BatchPatientSelection(patient_id=patient.id)],
            )
            item = db.get(PatientBatchItem, created.items[0].id)
            job = ProcessingJob(
                tenant_id=tenant.id,
                encounter_id=item.encounter_id,
                job_type="discharge_summary_generation",
                status="running",
            )
            db.add(job)
            db.flush()
            item.processing_job_id = job.id
            item.status = "processing"
            db.get(PatientBatch, created.id).status = "processing"
            db.commit()

            with self.assertRaises(HTTPException) as blocked:
                delete_patient_batch(
                    created.id,
                    self.request(),
                    None,
                    identity,
                    db,
                )
            self.assertEqual(blocked.exception.status_code, 409)
            self.assertIsNotNone(db.get(PatientBatch, created.id))
            self.assertEqual(db.get(ProcessingJob, job.id).status, "running")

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

    def test_cross_tenant_patient_is_not_accessible_and_legacy_encounter_id_is_ignored(self):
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
            result = self.create_batch(
                db,
                identity_b,
                [
                    BatchPatientSelection(
                        patient_id=patient_b.id,
                        encounter_id=encounter_a.id,
                    )
                ],
            )
            self.assertTrue(result.items[0].encounter_created)
            self.assertNotEqual(result.items[0].encounter.id, encounter_a.id)
            self.assertEqual(
                db.scalar(
                    select(func.count()).select_from(PatientBatch).where(
                        PatientBatch.tenant_id == tenant_b.id
                    )
                ),
                1,
            )

    def test_archived_patient_is_rejected_but_finalized_encounter_does_not_block_new_batch(self):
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
            encounter.summary.status = "finalized"
            db.commit()

            result = self.create_batch(
                db,
                identity,
                [BatchPatientSelection(patient_id=patient.id)],
            )
            self.assertTrue(result.items[0].encounter_created)
            self.assertNotEqual(result.items[0].encounter.id, encounter.id)
            db.refresh(encounter)
            self.assertEqual(encounter.summary.status, "finalized")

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

    def test_single_patient_upload_cannot_bypass_an_active_batch(self):
        with Session(self.engine) as db:
            tenant, _user, patient, identity = self.workspace(db)
            created = self.create_batch(
                db,
                identity,
                [BatchPatientSelection(patient_id=patient.id)],
            )
            item = created.items[0]
            payload = UploadCreateRequest(
                content_type="application/pdf",
                size_bytes=128,
                checksum_sha256="D" * 43 + "=",
                encounter_id=item.encounter.id,
                original_filename="outside-batch.pdf",
            )

            with patch("app.api.uploads.get_upload_storage") as storage_factory:
                with self.assertRaises(HTTPException) as blocked:
                    create_upload(
                        tenant.id,
                        payload,
                        self.request(),
                        Response(),
                        None,
                        identity,
                        db,
                    )

            self.assertEqual(blocked.exception.status_code, 409)
            storage_factory.assert_not_called()
            self.assertEqual(
                db.scalar(select(func.count()).select_from(UploadObject)),
                0,
            )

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

    def _add_upload(self, db, tenant, user, encounter, *, status="clean", filename="record.pdf"):
        upload = UploadObject(
            tenant_id=tenant.id,
            encounter_id=encounter.id,
            uploaded_by_user_id=user.id,
            original_filename=filename,
            storage_key=f"discharge-uploads/{tenant.id}/{uuid4()}",
            content_type="application/pdf",
            expected_bytes=128,
            checksum_sha256="C" * 43 + "=",
            status=status,
        )
        db.add(upload)
        db.flush()
        return upload

    def test_start_batch_processing_queues_one_job_per_patient(self):
        with Session(self.engine) as db:
            tenant, user, first_patient, identity = self.workspace(db)
            second_patient = Patient(
                tenant_id=tenant.id,
                owner_user_id=user.id,
                patient_code=f"PT-{uuid4().hex[:10].upper()}",
                name="Second Patient",
                phone="+919876543212",
            )
            db.add(second_patient)
            db.commit()
            created = self.create_batch(
                db,
                identity,
                [
                    BatchPatientSelection(patient_id=first_patient.id),
                    BatchPatientSelection(patient_id=second_patient.id),
                ],
            )
            items_by_patient = {item.patient.id: item for item in created.items}
            for patient_id in (first_patient.id, second_patient.id):
                encounter = db.get(Encounter, items_by_patient[patient_id].encounter.id)
                self._add_upload(db, tenant, user, encounter, filename=f"{patient_id}.pdf")
            db.commit()

            queued = start_patient_batch_processing(
                created.id,
                self.request(),
                None,
                identity,
                db,
            )

            self.assertEqual(queued.status, "queued")
            self.assertEqual(queued.patient_count, 2)
            self.assertEqual(queued.queued_count, 2)
            self.assertEqual(queued.processing_count, 0)
            self.assertEqual(queued.completed_count, 0)
            self.assertEqual(queued.failed_count, 0)
            for item in queued.items:
                persisted = db.get(PatientBatchItem, item.id)
                job = db.get(ProcessingJob, item.processing_job_id)
                self.assertEqual(persisted.status, "queued")
                self.assertEqual(job.status, "queued")
                self.assertEqual(job.tenant_id, tenant.id)
                self.assertEqual(job.encounter_id, persisted.encounter_id)
                self.assertEqual(job.job_type, "discharge_summary_generation")
                self.assertEqual(job.max_retries, 4)
                self.assertEqual(item.max_attempts, 4)

    def test_start_batch_processing_requires_all_documents_to_be_security_eligible(self):
        with Session(self.engine) as db:
            tenant, user, patient, identity = self.workspace(db)
            created = self.create_batch(
                db,
                identity,
                [BatchPatientSelection(patient_id=patient.id)],
            )
            item = created.items[0]
            encounter = db.get(Encounter, item.encounter.id)
            self._add_upload(db, tenant, user, encounter, status="clean")
            self._add_upload(db, tenant, user, encounter, status="quarantined", filename="pending.pdf")
            db.commit()

            with self.assertRaises(HTTPException) as blocked:
                start_patient_batch_processing(created.id, self.request(), None, identity, db)
            self.assertEqual(blocked.exception.status_code, 409)
            self.assertEqual(db.get(PatientBatch, created.id).status, "created")
            self.assertEqual(
                db.scalar(select(func.count()).select_from(ProcessingJob)),
                0,
            )

    def test_rejected_upload_does_not_block_clean_replacement(self):
        with Session(self.engine) as db:
            tenant, user, patient, identity = self.workspace(db)
            created = self.create_batch(
                db,
                identity,
                [BatchPatientSelection(patient_id=patient.id)],
            )
            item = created.items[0]
            encounter = db.get(Encounter, item.encounter.id)
            self._add_upload(db, tenant, user, encounter, status="rejected", filename="rejected.pdf")
            self._add_upload(db, tenant, user, encounter, status="clean", filename="replacement.pdf")
            db.commit()

            queued = start_patient_batch_processing(
                created.id,
                self.request(),
                None,
                identity,
                db,
            )

            self.assertEqual(queued.status, "queued")
            self.assertEqual(queued.queued_count, 1)

    def test_batch_submission_is_atomic_when_a_later_patient_has_pending_uploads(self):
        with Session(self.engine) as db:
            tenant, user, first_patient, identity = self.workspace(db)
            second_patient = Patient(
                tenant_id=tenant.id,
                owner_user_id=user.id,
                patient_code=f"PT-{uuid4().hex[:10].upper()}",
                name="Second Patient",
                phone="+919876543214",
            )
            db.add(second_patient)
            db.commit()

            created = self.create_batch(
                db,
                identity,
                [
                    BatchPatientSelection(patient_id=first_patient.id),
                    BatchPatientSelection(patient_id=second_patient.id),
                ],
            )
            items_by_patient = {item.patient.id: item for item in created.items}
            first_encounter = db.get(Encounter, items_by_patient[first_patient.id].encounter.id)
            second_encounter = db.get(Encounter, items_by_patient[second_patient.id].encounter.id)
            self._add_upload(db, tenant, user, first_encounter, status="clean", filename="first.pdf")
            self._add_upload(db, tenant, user, second_encounter, status="quarantined", filename="second-pending.pdf")
            db.commit()

            with self.assertRaises(HTTPException) as blocked:
                start_patient_batch_processing(created.id, self.request(), None, identity, db)

            self.assertEqual(blocked.exception.status_code, 409)
            self.assertEqual(
                db.scalar(select(func.count()).select_from(ProcessingJob)),
                0,
            )
            self.assertEqual(db.get(PatientBatch, created.id).status, "created")
            self.assertTrue(
                all(db.get(PatientBatchItem, item.id).status == "selected" for item in created.items)
            )

    def test_start_batch_processing_requires_at_least_one_document_per_patient(self):
        with Session(self.engine) as db:
            _tenant, _user, patient, identity = self.workspace(db)
            created = self.create_batch(
                db,
                identity,
                [BatchPatientSelection(patient_id=patient.id)],
            )
            with self.assertRaises(HTTPException) as blocked:
                start_patient_batch_processing(created.id, self.request(), None, identity, db)
            self.assertEqual(blocked.exception.status_code, 409)
            self.assertEqual(db.get(PatientBatch, created.id).status, "created")

    def test_manual_retry_requeues_only_the_failed_patient(self):
        with Session(self.engine) as db:
            tenant, user, first_patient, identity = self.workspace(db)
            second_patient = Patient(
                tenant_id=tenant.id,
                owner_user_id=user.id,
                patient_code=f"PT-{uuid4().hex[:10].upper()}",
                name="Second Patient",
                phone="+919876543213",
            )
            db.add(second_patient)
            db.commit()
            created = self.create_batch(
                db,
                identity,
                [
                    BatchPatientSelection(patient_id=first_patient.id),
                    BatchPatientSelection(patient_id=second_patient.id),
                ],
            )
            first_item_response, second_item_response = created.items
            first_item = db.get(PatientBatchItem, first_item_response.id)
            second_item = db.get(PatientBatchItem, second_item_response.id)
            job = ProcessingJob(
                tenant_id=tenant.id,
                encounter_id=first_item.encounter_id,
                job_type="discharge_summary_generation",
                status="failed",
                retry_count=1,
                max_retries=4,
                failure_details="Storage unavailable",
            )
            db.add(job)
            db.flush()
            first_item.processing_job_id = job.id
            first_item.status = "failed"
            first_item.attempt_count = 1
            first_item.max_attempts = 4
            second_item.status = "completed"
            db.commit()

            result = retry_patient_batch_item(
                created.id,
                first_item.id,
                self.request(),
                None,
                identity,
                db,
            )

            self.assertEqual(result.status, "queued")
            self.assertEqual(result.queued_count, 1)
            self.assertEqual(result.completed_count, 1)
            self.assertEqual(result.failed_count, 0)
            self.assertEqual(db.get(PatientBatchItem, first_item.id).status, "queued")
            self.assertEqual(db.get(PatientBatchItem, second_item.id).status, "completed")
            self.assertEqual(db.get(ProcessingJob, job.id).status, "queued")

    def test_batch_processing_and_retry_endpoints_are_tenant_scoped(self):
        with Session(self.engine) as db:
            tenant_a, _user_a, patient_a, identity_a = self.workspace(db, "First")
            tenant_b, _user_b, _patient_b, identity_b = self.workspace(db, "Second")
            db.info["tenant_id"] = tenant_a.id
            created = self.create_batch(
                db,
                identity_a,
                [BatchPatientSelection(patient_id=patient_a.id)],
            )
            db.info["tenant_id"] = tenant_b.id
            with self.assertRaises(HTTPException) as process_denied:
                start_patient_batch_processing(created.id, self.request(), None, identity_b, db)
            self.assertEqual(process_denied.exception.status_code, 404)
            with self.assertRaises(HTTPException) as retry_denied:
                retry_patient_batch_item(
                    created.id,
                    created.items[0].id,
                    self.request(),
                    None,
                    identity_b,
                    db,
                )
            self.assertEqual(retry_denied.exception.status_code, 404)

    def test_batch_zip_rejects_batches_without_individually_finalized_pdfs(self):
        with Session(self.engine) as db:
            _tenant, _user, patient, identity = self.workspace(db)
            result = self.create_batch(
                db,
                identity,
                [BatchPatientSelection(patient_id=patient.id)],
            )

            self.assertFalse(result.items[0].finalized_pdf_available)
            self.assertIsNone(result.items[0].finalized_draft_version_id)
            with self.assertRaises(HTTPException) as not_finalized:
                download_finalized_batch_pdfs(result.id, identity, db)
            self.assertEqual(not_finalized.exception.status_code, 409)
            self.assertIn("No finalized PDFs", not_finalized.exception.detail)

    def test_batch_zip_contains_only_patients_with_finalized_completed_pdfs(self):
        with Session(self.engine) as db:
            tenant, user, patient_a, identity = self.workspace(db)
            patient_b = Patient(
                tenant_id=tenant.id,
                owner_user_id=user.id,
                patient_code=f"PT-{uuid4().hex[:10].upper()}",
                name="Second Patient",
                phone="+919876543211",
            )
            db.add(patient_b)
            db.commit()
            result = self.create_batch(
                db,
                identity,
                [
                    BatchPatientSelection(patient_id=patient_a.id),
                    BatchPatientSelection(patient_id=patient_b.id),
                ],
            )
            fake_pdf = SimpleNamespace(
                storage_key=f"generated-pdfs/{tenant.id}/{result.items[0].encounter.id}/versions/{uuid4()}"
            )
            with patch(
                "app.api.batches._finalized_pdf_map",
                return_value={result.items[0].encounter.id: (object(), fake_pdf)},
            ), patch("app.api.batches.get_pdf_storage") as get_storage:
                get_storage.return_value.read_pdf.return_value = b"%PDF-1.7 finalized"
                response = download_finalized_batch_pdfs(result.id, identity, db)

            self.assertEqual(response.media_type, "application/zip")
            with ZipFile(BytesIO(response.body)) as archive:
                self.assertEqual(len(archive.namelist()), 1)
                self.assertTrue(archive.namelist()[0].startswith(result.items[0].patient.patient_code))
                self.assertEqual(archive.read(archive.namelist()[0]), b"%PDF-1.7 finalized")
            get_storage.return_value.read_pdf.assert_called_once_with(fake_pdf.storage_key, tenant.id)

    def test_batch_zip_includes_exact_doctor_approved_version_with_audit_and_completed_pdf(self):
        with Session(self.engine) as db:
            tenant, user, patient, identity = self.workspace(db)
            batch = self.create_batch(db, identity, [BatchPatientSelection(patient_id=patient.id)])
            item = batch.items[0]
            encounter = db.get(Encounter, item.encounter.id)
            summary = encounter.summary
            summary.status = "approved"
            generation = GenerationRun(
                tenant_id=tenant.id, encounter_id=encounter.id, status="success", provider="test-provider",
            )
            db.add(generation)
            db.flush()
            draft = DraftVersion(
                tenant_id=tenant.id,
                encounter_id=encounter.id,
                generation_id=generation.id,
                version_number=1,
                status="approved",
                approved_by_user_id=user.id,
                approved_at=datetime.now(timezone.utc),
                content={"status": "draft", "requires_clinician_review": True, "sections": {"diagnosis": {"text": "Verified diagnosis"}}},
            )
            db.add(draft)
            db.flush()
            db.add_all([
                DoctorReview(tenant_id=tenant.id, encounter_id=encounter.id, draft_version_id=draft.id, reviewer_user_id=user.id, decision="approved"),
                GeneratedPDF(tenant_id=tenant.id, encounter_id=encounter.id, draft_version_id=draft.id, storage_key=f"generated-pdfs/{tenant.id}/{encounter.id}/versions/{draft.id}", status="completed"),
                AuditEvent(tenant_id=tenant.id, actor_user_id=user.id, actor_type="user", action="encounter.doctor_review.approved", resource_type="encounter", resource_id=encounter.id, outcome="success", reason_code="approved"),
            ])
            db.commit()
            restored = get_patient_batch(batch.id, identity, db)
            self.assertTrue(restored.items[0].finalized_pdf_available)
            self.assertEqual(restored.items[0].finalized_draft_version_id, draft.id)
            pdf_key = f"generated-pdfs/{tenant.id}/{encounter.id}/versions/{draft.id}"
            with patch("app.api.batches.get_pdf_storage") as get_storage:
                get_storage.return_value.read_pdf.return_value = b"%PDF-1.7 approved patient summary"
                response = download_finalized_batch_pdfs(batch.id, identity, db)
            self.assertEqual(response.media_type, "application/zip")
            with ZipFile(BytesIO(response.body)) as archive:
                self.assertEqual(len(archive.namelist()), 1)
                self.assertTrue(archive.namelist()[0].startswith(patient.patient_code))
                self.assertEqual(archive.read(archive.namelist()[0]), b"%PDF-1.7 approved patient summary")
            get_storage.return_value.read_pdf.assert_called_once_with(pdf_key, tenant.id)

    def test_batch_zip_is_tenant_scoped(self):
        with Session(self.engine) as db:
            tenant_a, _user_a, patient_a, identity_a = self.workspace(db, "First")
            tenant_b, _user_b, _patient_b, identity_b = self.workspace(db, "Second")
            db.info["tenant_id"] = tenant_a.id
            result = self.create_batch(
                db,
                identity_a,
                [BatchPatientSelection(patient_id=patient_a.id)],
            )
            db.info["tenant_id"] = tenant_b.id
            with self.assertRaises(HTTPException) as not_found:
                download_finalized_batch_pdfs(result.id, identity_b, db)
            self.assertEqual(not_found.exception.status_code, 404)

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
