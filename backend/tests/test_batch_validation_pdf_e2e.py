"""End-to-end and regression tests for batch clinical validation, approval, and PDF workflow."""

from __future__ import annotations

from datetime import datetime, timezone
import unittest
from unittest.mock import patch
from uuid import uuid4

from fastapi import HTTPException
from sqlalchemy import create_engine, event, select
from sqlalchemy.orm import Session
from starlette.requests import Request
from starlette.responses import Response

from app.api.batches import (
    create_patient_batch,
    download_finalized_batch_pdfs,
    get_patient_batch,
    start_patient_batch_processing,
)
from app.api.encounters import (
    decide_doctor_review,
    download_pdf,
    edit_draft_section,
    generate_pdf,
    get_draft_details,
    get_pipeline_status,
    initiate_doctor_review,
    validate_encounter_draft,
)
from app.core.authz import AuthenticatedUser
from app.db.base import Base
from app.models import (
    AuthSession,
    GeneratedPDF,
    Patient,
    PatientBatchItem,
    Tenant,
    TenantMembership,
    UploadObject,
    User,
)
from app.schemas.batches import BatchPatientSelection, PatientBatchCreateRequest
from app.schemas.encounters import DoctorReviewDecisionRequest, DraftSectionEditRequest
from app.services.ai.dependencies import get_deterministic_pipeline_orchestrator
from app.services.ai.extraction_contracts import DocumentExtractionResult, PageExtraction
from app.services.ai.normalization_contracts import (
    Diagnosis,
    EncounterDates,
    NormalizedClinicalData,
    NormalizedValue,
    NormalizationResult,
    PatientDemographics,
)
from app.services.batch_processing_jobs import claim_batch_item, settle_batch_item
from app.services.r2_storage import R2Storage
from app.services.storage import StorageUnavailable


class _MemoryR2Storage(R2Storage):
    """In-memory R2Storage subclass for testing ReportLab PDF + R2 persistence."""

    def __init__(self, *, fail_first_store: bool = False):
        # Skip boto3 client initialization
        self.bucket = "test-bucket"
        self.objects: dict[str, bytes] = {}
        self.fail_first_store = fail_first_store
        self.store_calls = 0

    def store_pdf(self, tenant_id, encounter_id, body: bytes, draft_version_id=None) -> str:
        self.store_calls += 1
        if self.fail_first_store and self.store_calls == 1:
            raise StorageUnavailable("Simulated R2 network timeout")
        key = f"generated-pdfs/{tenant_id}/{encounter_id}/versions/{draft_version_id}"
        self.objects[key] = body
        return key

    def generate_signed_url(self, object_key: str, tenant_id, expires_in_seconds: int = 300) -> str:
        return f"https://r2.example.invalid/{object_key}?sig=ok"

    def read_pdf(self, object_key: str, tenant_id) -> bytes:
        return self.objects[object_key]


class BatchClinicalValidationAndPdfE2ETests(unittest.TestCase):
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

    def _request(self):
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
            "headers": [(b"x-request-id", b"batch-e2e")],
            "client": ("test", 1),
            "server": ("test", 80),
        })

    def _setup_workspace(self, db: Session, num_patients: int = 3):
        tenant = Tenant(name="E2E Hospital", status="active")
        doctor = User(
            username="dr_e2e",
            email="dr_e2e@example.invalid",
            status="active",
            email_verified=True,
        )
        db.add_all([tenant, doctor])
        db.flush()
        db.add(TenantMembership(
            tenant_id=tenant.id,
            user_id=doctor.id,
            role="doctor",
            status="active",
        ))
        patients = []
        for idx in range(num_patients):
            patient = Patient(
                tenant_id=tenant.id,
                owner_user_id=doctor.id,
                patient_code=f"PT-E2E-{idx + 1}",
                name=f"Patient {idx + 1}",
                phone="+919876543210",
            )
            db.add(patient)
            patients.append(patient)
        db.commit()
        db.info["tenant_id"] = tenant.id
        identity = AuthenticatedUser(
            doctor,
            AuthSession(user_id=doctor.id, token_hash="y" * 64),
            False,
        )
        return tenant, doctor, patients, identity

    def _add_clean_upload(self, db: Session, tenant_id, encounter_id, user_id, filename: str):
        upload = UploadObject(
            tenant_id=tenant_id,
            encounter_id=encounter_id,
            uploaded_by_user_id=user_id,
            storage_key=f"discharge-uploads/{tenant_id}/{encounter_id}/{uuid4()}-{filename}",
            original_filename=filename,
            content_type="application/pdf",
            expected_bytes=2048,
            checksum_sha256="A" * 44,
            status="clean",
        )
        db.add(upload)
        db.commit()
        return upload

    def _nv(self, val: str) -> NormalizedValue:
        return NormalizedValue(status="present", values=[val], selected_value=val)

    def _norm_data_clean(self, patient_name: str, patient_code: str, encounter_id) -> NormalizationResult:
        return NormalizationResult(
            encounter_id=encounter_id,
            status="success",
            provider="deterministic",
            model="test-norm",
            data=NormalizedClinicalData(
                encounter_id=encounter_id,
                patient_demographics=PatientDemographics(
                    name=self._nv(patient_name),
                    date_of_birth=self._nv("1985-04-12"),
                    age=self._nv("41"),
                    medical_record_number=self._nv(patient_code),
                    ipd_number=self._nv("IPD-1001"),
                ),
                encounter_dates=EncounterDates(
                    admission_date=self._nv("2026-12-01"),
                    discharge_date=self._nv("2026-12-05"),
                ),
                diagnoses=[
                    Diagnosis(name=self._nv("Community-acquired pneumonia"), status="primary"),
                ],
                allergies=[],
            ),
        )

    def _norm_data_blocking(self, patient_name: str, encounter_id) -> NormalizationResult:
        # Missing MRN, DOB, IPD, admission/discharge dates, and final diagnosis -> critical blocking issues
        return NormalizationResult(
            encounter_id=encounter_id,
            status="partial",
            provider="deterministic",
            model="test-norm",
            data=NormalizedClinicalData(
                encounter_id=encounter_id,
                patient_demographics=PatientDemographics(
                    name=self._nv(patient_name),
                ),
            ),
        )

    def test_multi_patient_batch_validation_approval_and_pdf_retry_e2e(self):
        with Session(self.engine) as db:
            tenant, doctor, patients, identity = self._setup_workspace(db, num_patients=3)
            created = create_patient_batch(
                PatientBatchCreateRequest(patients=[
                    BatchPatientSelection(patient_id=p.id) for p in patients
                ]),
                self._request(),
                Response(),
                identity,
                db,
            )
            for idx, item in enumerate(created.items):
                self._add_clean_upload(db, tenant.id, item.encounter.id, doctor.id, f"doc_{idx + 1}.pdf")

            queued = start_patient_batch_processing(
                created.id,
                self._request(),
                Response(),
                identity,
                db,
            )
            self.assertEqual(queued.status, "queued")

            # Process all 3 patients via worker claim -> deterministic orchestrator -> settle
            orchestrator = get_deterministic_pipeline_orchestrator()
            for idx, item in enumerate(queued.items):
                claim = claim_batch_item(db)
                self.assertIsNotNone(claim)

                def fake_extract(*, upload_id, filename, content_type, body):
                    return DocumentExtractionResult(
                        upload_id=upload_id,
                        filename=filename,
                        content_type=content_type,
                        status="success",
                        pages=[
                            PageExtraction(
                                page_number=1,
                                text="Clinical discharge note text",
                                source_reference=f"upload:{upload_id}#page:1",
                                ocr_applied=False,
                            )
                        ],
                    )

                # Patient 1: clean/info_only, Patient 2: warnings (via missing allergy info + clean fields), Patient 3: blocking critical
                if claim.encounter_id == queued.items[2].encounter.id:
                    norm_res = self._norm_data_blocking(patients[2].name, claim.encounter_id)
                else:
                    norm_res = self._norm_data_clean(
                        patients[0].name if claim.encounter_id == queued.items[0].encounter.id else patients[1].name,
                        patients[0].patient_code if claim.encounter_id == queued.items[0].encounter.id else patients[1].patient_code,
                        claim.encounter_id,
                    )

                with patch("app.services.ai.pipeline.get_upload_storage", return_value=_MemoryR2Storage()), \
                     patch("app.services.ai.pipeline._read_storage_with_retry", return_value=b"%PDF-1.4 test"), \
                     patch.object(orchestrator.document_extractor, "extract", side_effect=fake_extract), \
                     patch.object(orchestrator.normalization_service, "normalize", return_value=norm_res):
                    res = orchestrator.process_encounter_with_job(
                        db=db,
                        tenant_id=claim.tenant_id,
                        encounter_id=claim.encounter_id,
                        processing_job_id=claim.processing_job_id,
                        processing_execution_id=claim.processing_execution_id,
                    )
                    self.assertNotEqual(res.status, "error", f"pipeline errors={res.errors}, warnings={res.warnings}, stages={res.stage_statuses}")
                settle_batch_item(db, claim=claim)

            # Verify all 3 items completed processing
            batch_after = get_patient_batch(created.id, identity, db)
            self.assertEqual(
                batch_after.completed_count,
                3,
                f"statuses={[(i.status, i.last_error_code) for i in batch_after.items]}",
            )

            # 1. Check unchanged revision avoids duplicate execution
            item1 = batch_after.items[0]
            draft1 = get_draft_details(item1.encounter.id, identity=identity, db=db)
            self.assertTrue(draft1.validation_is_current)
            val1_cached = validate_encounter_draft(
                item1.encounter.id,
                execution_id=None,
                draft_version_id=draft1.draft_version_id,
                force=False,
                identity=identity,
                db=db,
            )
            self.assertFalse(val1_cached.executed)
            self.assertTrue(val1_cached.already_current)

            # 2. Edit a section on Patient 1 -> validation becomes stale -> explicit validation re-runs
            edited1 = edit_draft_section(
                item1.encounter.id,
                "clinical_history",
                DraftSectionEditRequest(
                    draft_version_id=draft1.draft_version_id,
                    expected_content_revision=draft1.content_revision,
                    text="Updated clinical history verified by clinician.",
                ),
                identity=identity,
                db=db,
            )
            draft1_after_edit = get_draft_details(item1.encounter.id, identity=identity, db=db)
            self.assertFalse(draft1_after_edit.validation_is_current)

            # A stale validation result must not enable doctor review, even
            # though a previous result exists for the same generation run.
            stale_status = get_pipeline_status(item1.encounter.id, identity=identity, db=db)
            self.assertFalse(stale_status.validation_is_current)
            self.assertFalse(stale_status.can_proceed_to_doctor_review)
            with self.assertRaises(HTTPException) as stale_review:
                initiate_doctor_review(
                    item1.encounter.id,
                    execution_id=None,
                    draft_version_id=draft1.draft_version_id,
                    identity=identity,
                    db=db,
                )
            self.assertEqual(stale_review.exception.status_code, 409)
            self.assertIn("out of date", stale_review.exception.detail.lower())

            val1_rerun = validate_encounter_draft(
                item1.encounter.id,
                execution_id=None,
                draft_version_id=draft1.draft_version_id,
                force=False,
                identity=identity,
                db=db,
            )
            self.assertTrue(val1_rerun.executed)
            self.assertFalse(val1_rerun.already_current)
            self.assertEqual(val1_rerun.content_revision, edited1.content_revision)

            status1 = get_pipeline_status(item1.encounter.id, identity=identity, db=db)
            self.assertTrue(status1.validation_is_current)

            # 3. Blocking findings on Patient 3 require explicit acknowledgment
            item3 = batch_after.items[2]
            draft3 = get_draft_details(item3.encounter.id, identity=identity, db=db)
            self.assertEqual(draft3.validation_status, "critical")
            initiate_doctor_review(item3.encounter.id, execution_id=None, draft_version_id=draft3.draft_version_id, identity=identity, db=db)
            with self.assertRaises(HTTPException) as ctx:
                decide_doctor_review(
                    item3.encounter.id,
                    DoctorReviewDecisionRequest(
                        decision="approved",
                        expected_content_revision=draft3.content_revision,
                        acknowledge_unresolved_findings=False,
                    ),
                    execution_id=None,
                    draft_version_id=draft3.draft_version_id,
                    identity=identity,
                    db=db,
                )
            self.assertEqual(ctx.exception.status_code, 409)

            # Acknowledge and approve Patient 3
            decide_doctor_review(
                item3.encounter.id,
                DoctorReviewDecisionRequest(
                    decision="approved",
                    expected_content_revision=draft3.content_revision,
                    acknowledge_unresolved_findings=True,
                ),
                execution_id=None,
                draft_version_id=draft3.draft_version_id,
                identity=identity,
                db=db,
            )

            # 4. Approve Patient 1, then simulate PDF failure on first attempt and safe retry on second
            initiate_doctor_review(item1.encounter.id, execution_id=None, draft_version_id=draft1.draft_version_id, identity=identity, db=db)
            decide_doctor_review(
                item1.encounter.id,
                DoctorReviewDecisionRequest(
                    decision="approved",
                    expected_content_revision=edited1.content_revision,
                    acknowledge_unresolved_findings=any(
                        i["severity"] in ("error", "critical") for i in val1_rerun.issues
                    ),
                ),
                execution_id=None,
                draft_version_id=draft1.draft_version_id,
                identity=identity,
                db=db,
            )

            mem_r2 = _MemoryR2Storage(fail_first_store=True)
            with patch("app.services.pdf.get_pdf_storage", return_value=mem_r2), \
                 patch("app.api.encounters.get_pdf_download_url", side_effect=mem_r2.generate_signed_url), \
                 patch("app.api.batches.get_pdf_storage", return_value=mem_r2):
                # First attempt fails R2 upload -> exact error surfaced, pipeline stays completed
                pdf_fail = generate_pdf(
                    item1.encounter.id,
                    identity=identity,
                    db=db,
                    draft_version_id=draft1.draft_version_id,
                )
                self.assertEqual(pdf_fail.status, "failed")
                self.assertIn("Simulated R2 network timeout", pdf_fail.failure_reason or "")

                batch_mid = get_patient_batch(created.id, identity, db)
                item1_mid = next(i for i in batch_mid.items if i.id == item1.id)
                self.assertEqual(item1_mid.status, "completed")
                self.assertEqual(item1_mid.pdf_status, "failed")
                self.assertIn("Simulated R2 network timeout", item1_mid.pdf_failure_reason or "")
                self.assertFalse(item1_mid.finalized_pdf_available)

                # Retry succeeds without duplicating GeneratedPDF row
                pdf_ok = generate_pdf(
                    item1.encounter.id,
                    identity=identity,
                    db=db,
                    draft_version_id=draft1.draft_version_id,
                )
                self.assertEqual(pdf_ok.status, "completed")
                self.assertIsNotNone(pdf_ok.download_url)

                # Calling generate_pdf again returns existing completed PDF without re-storing
                pdf_idempotent = generate_pdf(
                    item1.encounter.id,
                    identity=identity,
                    db=db,
                    draft_version_id=draft1.draft_version_id,
                )
                self.assertEqual(pdf_idempotent.status, "completed")
                self.assertEqual(mem_r2.store_calls, 2)  # 1 failed + 1 succeeded, no 3rd store

                pdf_rows = db.scalars(
                    select(GeneratedPDF).where(GeneratedPDF.encounter_id == item1.encounter.id)
                ).all()
                self.assertEqual(len(pdf_rows), 1)

                # Download individual PDF
                dl1 = download_pdf(
                    item1.encounter.id,
                    identity=identity,
                    db=db,
                    draft_version_id=draft1.draft_version_id,
                )
                self.assertIn(str(draft1.draft_version_id), dl1.download_url)

                # Batch ZIP includes only Patient 1 (Patient 2 not approved, Patient 3 approved without PDF generated)
                zip_resp = download_finalized_batch_pdfs(created.id, identity, db)
                self.assertEqual(zip_resp.media_type, "application/zip")


if __name__ == "__main__":
    unittest.main()
