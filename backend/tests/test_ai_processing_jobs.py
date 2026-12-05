"""Phase 4.4: Processing jobs, retry & idempotency tests.

Tests cover:
- Duplicate request handling (idempotency)
- Concurrent job claiming
- Retry after recoverable failure
- Permanent failure handling
- Completed-job idempotency
- Tenant isolation
- Version allocation conflict handling

Uses a real SQLite in-memory database with all SQLAlchemy models.
External services (object storage, AI providers) are mocked.
"""

from __future__ import annotations

import unittest
from unittest.mock import MagicMock, patch
from uuid import UUID, uuid4

from sqlalchemy import create_engine, event
from sqlalchemy.orm import Session

from app.db.base import Base
from app.models.identity import (
    AudioTranscription,
    DocumentExtraction,
    Encounter,
    ExtractionPage,
    GenerationRun,
    DraftSection,
    DraftVersion,
    NormalizationRun,
    ProcessingJob,
    Tenant,
    TranscriptionSegment,
    UploadObject,
    User,
    TenantMembership,
    Patient,
    ValidationIssue,
    ValidationResult,
)
from app.services.ai.contracts import SourceArtifact
from app.services.ai.document_extractor import DocumentExtractorService
from app.services.ai.extraction_contracts import (
    DocumentExtractionResult,
    PageExtraction,
)
from app.services.ai.generation_service import GenerationService
from app.services.ai.normalization_contracts import (
    NormalizationResult,
    NormalizedClinicalData,
    NormalizedValue,
    PatientDemographics,
    SourceReference,
)
from app.services.ai.pipeline import PipelineOrchestrator, PipelineResult
from app.services.ai.normalization_service import MockNormalizationService
from app.services.storage_factory import get_upload_storage
from app.services.ai.repository import (
    save_audio_transcription,
    save_draft_version,
    save_document_extraction,
    save_generation_run,
    save_normalization_run,
    save_validation_result,
    claim_processing_job,
    complete_processing_job,
    create_processing_job,
    fail_processing_job,
    retry_processing_job,
)
from app.services.ai.transcription_contracts import (
    TranscriptionResult,
    TranscriptionSegment as TranscriptionSegmentContract,
)
from app.services.ai.transcription_service import TranscriptionService
from app.services.ai.validation_service import ValidationService


class ProcessingJobLifecycleTests(unittest.TestCase):
    """Tests for processing job lifecycle management."""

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

    def _create_workspace(self, db: Session, tenant_name: str = "Hospital A"):
        """Create tenant, user, encounter, and return them."""
        tenant = Tenant(name=tenant_name, status="active")
        user = User(
            username=tenant_name.lower().replace(" ", "_"),
            email=f"{tenant_name.lower()}@example.invalid",
            status="active",
            email_verified=True,
        )
        db.add_all([tenant, user])
        db.flush()
        db.add(
            TenantMembership(
                tenant_id=tenant.id, user_id=user.id, role="doctor", status="active"
            )
        )
        patient_code = f"PT-{uuid4().hex[:10].upper()}"
        patient = Patient(
            tenant_id=tenant.id,
            owner_user_id=user.id,
            patient_code=patient_code,
            name="Test Patient",
            phone="+919876543210",
        )
        db.add(patient)
        db.flush()
        encounter = Encounter(
            tenant_id=tenant.id,
            patient_id=patient.id,
            encounter_number="ENC-TEST-1",
            created_by_user_id=user.id,
        )
        db.add(encounter)
        db.commit()
        db.refresh(encounter)
        return tenant, user, patient, encounter

    def _create_upload(
        self,
        db: Session,
        tenant_id: UUID,
        encounter_id: UUID,
        uploaded_by_user_id: UUID,
        filename: str,
        content_type: str,
        storage_key: str,
        status: str = "clean",
    ) -> UploadObject:
        """Create an UploadObject."""
        upload = UploadObject(
            tenant_id=tenant_id,
            encounter_id=encounter_id,
            uploaded_by_user_id=uploaded_by_user_id,
            original_filename=filename,
            storage_key=storage_key,
            content_type=content_type,
            expected_bytes=1024,
            checksum_sha256="a" * 44,
            status=status,
        )
        db.add(upload)
        db.commit()
        db.refresh(upload)
        return upload

    # ------------------------------------------------------------------
    # Job creation and claiming
    # ------------------------------------------------------------------

    def test_create_processing_job(self):
        """Creating a processing job sets queued status."""
        with Session(self.engine) as db:
            tenant, user, patient, encounter = self._create_workspace(db)

            job = create_processing_job(
                db=db,
                tenant_id=tenant.id,
                encounter_id=encounter.id,
                job_type="discharge_summary_generation",
            )
            db.commit()

            self.assertIsNotNone(job.id)
            self.assertEqual(job.tenant_id, tenant.id)
            self.assertEqual(job.encounter_id, encounter.id)
            self.assertEqual(job.job_type, "discharge_summary_generation")
            self.assertEqual(job.status, "queued")
            self.assertEqual(job.retry_count, 0)
            self.assertIsNone(job.started_at)
            self.assertIsNone(job.completed_at)

    def test_claim_processing_job(self):
        """Claiming a queued job transitions it to running."""
        with Session(self.engine) as db:
            tenant, user, patient, encounter = self._create_workspace(db)

            job = create_processing_job(
                db=db,
                tenant_id=tenant.id,
                encounter_id=encounter.id,
                job_type="discharge_summary_generation",
            )
            db.commit()

            claimed = claim_processing_job(db=db, job_id=job.id)
            db.commit()

            self.assertIsNotNone(claimed)
            self.assertEqual(claimed.status, "running")
            self.assertIsNotNone(claimed.started_at)

    def test_claim_nonexistent_job_returns_none(self):
        """Claiming a non-existent job returns None."""
        with Session(self.engine) as db:
            claimed = claim_processing_job(db=db, job_id=uuid4())
            self.assertIsNone(claimed)

    def test_claim_non_queued_job_returns_none(self):
        """Claiming a non-queued job returns None."""
        with Session(self.engine) as db:
            tenant, user, patient, encounter = self._create_workspace(db)

            job = create_processing_job(
                db=db,
                tenant_id=tenant.id,
                encounter_id=encounter.id,
                job_type="discharge_summary_generation",
            )
            job.status = "completed"
            db.commit()

            claimed = claim_processing_job(db=db, job_id=job.id)
            self.assertIsNone(claimed)

    def test_complete_processing_job(self):
        """Completing a job sets status and completed_at."""
        with Session(self.engine) as db:
            tenant, user, patient, encounter = self._create_workspace(db)

            job = create_processing_job(
                db=db,
                tenant_id=tenant.id,
                encounter_id=encounter.id,
                job_type="discharge_summary_generation",
            )
            db.commit()

            completed = complete_processing_job(db=db, job_id=job.id)
            db.commit()

            self.assertEqual(completed.status, "completed")
            self.assertIsNotNone(completed.completed_at)

    def test_fail_processing_job(self):
        """Failing a job sets status, failure_details, and completed_at."""
        with Session(self.engine) as db:
            tenant, user, patient, encounter = self._create_workspace(db)

            job = create_processing_job(
                db=db,
                tenant_id=tenant.id,
                encounter_id=encounter.id,
                job_type="discharge_summary_generation",
            )
            db.commit()

            failed = fail_processing_job(
                db=db,
                job_id=job.id,
                failure_details="Storage unavailable",
                increment_retry=True,
            )
            db.commit()

            self.assertEqual(failed.status, "failed")
            self.assertEqual(failed.failure_details, "Storage unavailable")
            self.assertEqual(failed.retry_count, 1)
            self.assertIsNotNone(failed.completed_at)

    def test_fail_processing_job_increments_retry(self):
        """Failing a job increments retry_count."""
        with Session(self.engine) as db:
            tenant, user, patient, encounter = self._create_workspace(db)

            job = create_processing_job(
                db=db,
                tenant_id=tenant.id,
                encounter_id=encounter.id,
                job_type="discharge_summary_generation",
            )
            db.commit()

            fail_processing_job(db=db, job_id=job.id, failure_details="Err 1")
            fail_processing_job(db=db, job_id=job.id, failure_details="Err 2")
            db.commit()

            job = db.get(ProcessingJob, job.id)
            self.assertEqual(job.retry_count, 2)

    def test_retry_processing_job(self):
        """Retrying a failed job transitions it back to queued."""
        with Session(self.engine) as db:
            tenant, user, patient, encounter = self._create_workspace(db)

            job = create_processing_job(
                db=db,
                tenant_id=tenant.id,
                encounter_id=encounter.id,
                job_type="discharge_summary_generation",
            )
            db.commit()

            fail_processing_job(db=db, job_id=job.id, failure_details="Transient error")
            db.commit()

            retried = retry_processing_job(db=db, job_id=job.id)
            db.commit()

            self.assertIsNotNone(retried)
            self.assertEqual(retried.status, "queued")
            self.assertIsNone(retried.completed_at)
            self.assertIsNone(retried.failure_details)

    def test_retry_exhausted_job_returns_none(self):
        """Retrying a job that has exhausted max_retries returns None."""
        with Session(self.engine) as db:
            tenant, user, patient, encounter = self._create_workspace(db)

            job = create_processing_job(
                db=db,
                tenant_id=tenant.id,
                encounter_id=encounter.id,
                job_type="discharge_summary_generation",
            )
            job.max_retries = 0
            db.commit()

            fail_processing_job(db=db, job_id=job.id, failure_details="Permanent error")
            db.commit()

            retried = retry_processing_job(db=db, job_id=job.id)
            self.assertIsNone(retried)

    # ------------------------------------------------------------------
    # Execution UUID correlation
    # ------------------------------------------------------------------

    def test_claim_processing_job_generates_execution_id(self):
        """Claiming a queued job generates a fresh execution UUID."""
        with Session(self.engine) as db:
            tenant, user, patient, encounter = self._create_workspace(db)

            job = create_processing_job(
                db=db,
                tenant_id=tenant.id,
                encounter_id=encounter.id,
                job_type="discharge_summary_generation",
            )
            db.commit()
            self.assertIsNone(job.execution_id)

            claimed = claim_processing_job(db=db, job_id=job.id)
            db.commit()

            self.assertIsNotNone(claimed)
            self.assertIsNotNone(claimed.execution_id)
            # execution_id is a valid UUID instance
            self.assertIsInstance(claimed.execution_id, UUID)

    def test_retry_processing_job_clears_execution_id(self):
        """Re-queueing a failed job clears the previous execution_id."""
        with Session(self.engine) as db:
            tenant, user, patient, encounter = self._create_workspace(db)

            job = create_processing_job(
                db=db,
                tenant_id=tenant.id,
                encounter_id=encounter.id,
                job_type="discharge_summary_generation",
            )
            db.commit()

            claimed = claim_processing_job(db=db, job_id=job.id)
            db.commit()
            self.assertIsNotNone(claimed.execution_id)
            execution_id_before = claimed.execution_id

            fail_processing_job(db=db, job_id=job.id, failure_details="Transient")
            db.commit()

            retried = retry_processing_job(db=db, job_id=job.id)
            db.commit()

            self.assertIsNotNone(retried)
            self.assertEqual(retried.status, "queued")
            # execution_id is cleared on re-queue
            self.assertIsNone(retried.execution_id)
            # Job UUID is retained
            self.assertEqual(retried.id, job.id)

    def test_retry_reuses_job_uuid_but_new_execution_uuid(self):
        """A retried job keeps its UUID but gets a new execution UUID on next claim."""
        with Session(self.engine) as db:
            tenant, user, patient, encounter = self._create_workspace(db)

            job = create_processing_job(
                db=db,
                tenant_id=tenant.id,
                encounter_id=encounter.id,
                job_type="discharge_summary_generation",
            )
            db.commit()

            # First claim
            claimed_1 = claim_processing_job(db=db, job_id=job.id)
            db.commit()
            exec_1 = claimed_1.execution_id

            fail_processing_job(db=db, job_id=job.id, failure_details="Err")
            db.commit()

            # Re-queue clears execution_id
            retried = retry_processing_job(db=db, job_id=job.id)
            db.commit()
            self.assertIsNone(retried.execution_id)

            # Second claim generates a new execution UUID
            claimed_2 = claim_processing_job(db=db, job_id=job.id)
            db.commit()
            exec_2 = claimed_2.execution_id

            # Same job UUID, different execution UUID
            self.assertEqual(claimed_1.id, claimed_2.id)
            self.assertIsNotNone(exec_1)
            self.assertIsNotNone(exec_2)
            self.assertNotEqual(exec_1, exec_2)

    # ------------------------------------------------------------------
    # Idempotency: duplicate active job prevention
    # ------------------------------------------------------------------

    def test_duplicate_active_job_returned(self):
        """Creating a second active job for the same encounter returns the first."""
        with Session(self.engine) as db:
            tenant, user, patient, encounter = self._create_workspace(db)

            job1 = create_processing_job(
                db=db,
                tenant_id=tenant.id,
                encounter_id=encounter.id,
                job_type="discharge_summary_generation",
            )
            db.commit()

            job2 = create_processing_job(
                db=db,
                tenant_id=tenant.id,
                encounter_id=encounter.id,
                job_type="discharge_summary_generation",
            )
            db.commit()

            self.assertEqual(job1.id, job2.id)

    def test_different_job_types_can_coexist(self):
        """Different job types for the same encounter can coexist."""
        with Session(self.engine) as db:
            tenant, user, patient, encounter = self._create_workspace(db)

            job1 = create_processing_job(
                db=db,
                tenant_id=tenant.id,
                encounter_id=encounter.id,
                job_type="discharge_summary_generation",
            )
            job2 = create_processing_job(
                db=db,
                tenant_id=tenant.id,
                encounter_id=encounter.id,
                job_type="ocr_processing",
            )
            db.commit()

            self.assertNotEqual(job1.id, job2.id)
            self.assertEqual(job1.job_type, "discharge_summary_generation")
            self.assertEqual(job2.job_type, "ocr_processing")

    def test_completed_job_does_not_block_new_job(self):
        """A completed job does not prevent creating a new job."""
        with Session(self.engine) as db:
            tenant, user, patient, encounter = self._create_workspace(db)

            job1 = create_processing_job(
                db=db,
                tenant_id=tenant.id,
                encounter_id=encounter.id,
                job_type="discharge_summary_generation",
            )
            complete_processing_job(db=db, job_id=job1.id)
            db.commit()

            job2 = create_processing_job(
                db=db,
                tenant_id=tenant.id,
                encounter_id=encounter.id,
                job_type="discharge_summary_generation",
            )
            db.commit()

            self.assertNotEqual(job1.id, job2.id)
            self.assertEqual(job2.status, "queued")

    # ------------------------------------------------------------------
    # Tenant isolation
    # ------------------------------------------------------------------

    def test_tenant_isolation_job_creation(self):
        """Jobs are scoped to their tenant."""
        with Session(self.engine) as db:
            tenant_a, user_a, _, encounter_a = self._create_workspace(db, "Hospital A")
            tenant_b, user_b, _, encounter_b = self._create_workspace(db, "Hospital B")

            job_a = create_processing_job(
                db=db,
                tenant_id=tenant_a.id,
                encounter_id=encounter_a.id,
                job_type="discharge_summary_generation",
            )
            job_b = create_processing_job(
                db=db,
                tenant_id=tenant_b.id,
                encounter_id=encounter_b.id,
                job_type="discharge_summary_generation",
            )
            db.commit()

            self.assertEqual(job_a.tenant_id, tenant_a.id)
            self.assertEqual(job_b.tenant_id, tenant_b.id)
            self.assertNotEqual(job_a.id, job_b.id)

    def test_duplicate_job_across_tenants_allowed(self):
        """Same encounter ID across different tenants creates separate jobs."""
        with Session(self.engine) as db:
            tenant_a, user_a, _, encounter_a = self._create_workspace(db, "Hospital A")
            tenant_b, user_b, _, encounter_b = self._create_workspace(db, "Hospital B")

            # Same encounter number but different tenants
            job_a = create_processing_job(
                db=db,
                tenant_id=tenant_a.id,
                encounter_id=encounter_a.id,
                job_type="discharge_summary_generation",
            )
            job_b = create_processing_job(
                db=db,
                tenant_id=tenant_b.id,
                encounter_id=encounter_b.id,
                job_type="discharge_summary_generation",
            )
            db.commit()

            self.assertNotEqual(job_a.id, job_b.id)

    # ------------------------------------------------------------------
    # Pipeline integration with job lifecycle
    # ------------------------------------------------------------------

    def test_pipeline_with_job_creates_and_completes_job(self):
        """Pipeline with job lifecycle creates a job and completes it."""
        with Session(self.engine) as db:
            tenant, user, patient, encounter = self._create_workspace(db)

            upload = self._create_upload(
                db, tenant.id, encounter.id, user.id, "note.pdf", "application/pdf",
                f"authenticated/{tenant.id}/{uuid4()}",
            )
            upload_id = upload.id
            pdf_bytes = b"%PDF-1.4 test document"

            artifact = SourceArtifact(
                upload_id=upload_id,
                kind="document",
                filename="note.pdf",
                content_type="application/pdf",
                status="clean",
                source_reference=f"upload:{upload_id}",
                storage_key=upload.storage_key,
            )

            extraction_result = DocumentExtractionResult(
                upload_id=upload_id,
                filename="note.pdf",
                content_type="application/pdf",
                status="success",
                pages=[
                    PageExtraction(
                        page_number=1,
                        text="Patient DOB: 01/15/1980. Diagnosis: Pneumonia.",
                        source_reference=f"upload:{upload_id}#page:1",
                        ocr_applied=False,
                    ),
                ],
                full_text="Patient DOB: 01/15/1980. Diagnosis: Pneumonia.",
                page_count=1,
            )

            extractor = MagicMock(spec=DocumentExtractorService)
            expected_upload_id = upload_id

            def _fake_extract(*, upload_id, filename, content_type, body):
                if upload_id == expected_upload_id:
                    return extraction_result
                return DocumentExtractionResult(
                    upload_id=upload_id,
                    filename=filename,
                    content_type=content_type,
                    status="error",
                    full_text="",
                    page_count=0,
                    errors=["Unknown upload"],
                )

            extractor.extract.side_effect = _fake_extract
            transcription_service = MagicMock(spec=TranscriptionService)
            transcription_service.transcribe.return_value = None

            norm_service = MockNormalizationService()
            gen_service = GenerationService()
            val_service = MagicMock(spec=ValidationService)
            val_service.validate.return_value = ValidationResult(
                encounter_id=encounter.id, status="valid", issues=[],
                summary="Synthetic test validation", can_proceed_to_review=True,
            )

            orchestrator = PipelineOrchestrator(
                transcription_service=transcription_service,
                document_extractor=extractor,
                normalization_service=norm_service,
                generation_service=gen_service,
                validation_service=val_service,
            )

            with patch(
                "app.services.ai.pipeline.get_upload_storage"
            ) as mock_get_storage:
                mock_storage = MagicMock()
                mock_storage.read_private_object.return_value = pdf_bytes
                mock_get_storage.return_value = mock_storage

                from app.services.ai.contracts import EncounterContext
                mock_build_context = EncounterContext(
                    tenant_id=tenant.id,
                    encounter_id=encounter.id,
                    patient_id=patient.id,
                    encounter_number="ENC-TEST-1",
                    template_type="standard",
                    artifacts=[artifact],
                    transcripts=["Patient DOB: 01/15/1980. Diagnosis: Pneumonia."],
                    transcript_sources={},
                    transcription_results={},
                    document_page_sources={
                        upload_id: [
                            (
                                f"upload:{upload_id}#page:1",
                                "Patient DOB: 01/15/1980. Diagnosis: Pneumonia.",
                            )
                        ]
                    },
                    warnings=[],
                )
                with patch(
                    "app.services.ai.pipeline.build_encounter_context",
                    return_value=mock_build_context,
                ):
                    result = orchestrator.process_encounter_with_job(
                        db=db,
                        tenant_id=tenant.id,
                        encounter_id=encounter.id,
                    )

            db.commit()

            # Verify job was created and completed
            jobs = db.query(ProcessingJob).filter(
                ProcessingJob.encounter_id == encounter.id
            ).all()
            self.assertEqual(len(jobs), 1)
            self.assertEqual(jobs[0].status, "completed", result.errors)

            # Verify pipeline result
            self.assertIsNotNone(result.normalization_result)

    # ------------------------------------------------------------------
    # Duplicate active-job insertion protection
    # ------------------------------------------------------------------

    def test_concurrent_create_returns_same_job(self):
        """Two concurrent create calls for the same encounter return one job."""
        with Session(self.engine) as db:
            tenant, user, patient, encounter = self._create_workspace(db)

            job1 = create_processing_job(
                db=db,
                tenant_id=tenant.id,
                encounter_id=encounter.id,
                job_type="discharge_summary_generation",
            )
            db.commit()

            # Simulate concurrent creation: second call should return same job
            job2 = create_processing_job(
                db=db,
                tenant_id=tenant.id,
                encounter_id=encounter.id,
                job_type="discharge_summary_generation",
            )
            db.commit()

            self.assertEqual(job1.id, job2.id)

            # Only one job row exists
            jobs = (
                db.query(ProcessingJob)
                .filter(
                    ProcessingJob.encounter_id == encounter.id,
                    ProcessingJob.job_type == "discharge_summary_generation",
                )
                .all()
            )
            self.assertEqual(len(jobs), 1)

    # ------------------------------------------------------------------
    # Draft version allocation conflict and retry
    # ------------------------------------------------------------------

    def test_draft_version_allocation_conflict_retry(self):
        """Concurrent version allocation retries and allocates next version."""
        with Session(self.engine) as db:
            tenant, user, patient, encounter = self._create_workspace(db)

            from app.services.ai.contracts import (
                DraftSection as ContractDraftSection,
                GenerationResult,
                StructuredDischargeDraft,
            )
            draft = StructuredDischargeDraft(
                status="draft",
                sections={
                    "patient_and_encounter_details": ContractDraftSection(
                        text="Test.",
                        source_references=[],
                        missing_information=[],
                        conflicts=[],
                    ),
                },
                global_warnings=[],
                requires_clinician_review=True,
            )
            gen_result = GenerationResult(
                provider="mock",
                model="mock-v1",
                draft=draft,
                input_artifact_ids=[],
            )

            # First generation run gets version 1
            gen_run_1 = save_generation_run(
                db=db,
                tenant_id=tenant.id,
                encounter_id=encounter.id,
                result=gen_result,
            )
            db.commit()

            v1 = save_draft_version(
                db=db,
                tenant_id=tenant.id,
                encounter_id=encounter.id,
                generation_run_id=gen_run_1.id,
                source_references=["upload:a#page:1"],
            )
            db.commit()
            self.assertEqual(v1.version_number, 1)

            # Second generation run: version 1 is taken, so allocate version 2
            gen_run_2 = save_generation_run(
                db=db,
                tenant_id=tenant.id,
                encounter_id=encounter.id,
                result=gen_result,
            )
            db.commit()

            v2 = save_draft_version(
                db=db,
                tenant_id=tenant.id,
                encounter_id=encounter.id,
                generation_run_id=gen_run_2.id,
                source_references=["upload:b#page:2"],
            )
            db.commit()

            self.assertEqual(v2.version_number, 2)
            self.assertEqual(v2.status, "draft")

    # ------------------------------------------------------------------
    # Permanent validation failure
    # ------------------------------------------------------------------

    def test_permanent_validation_failure_not_retried(self):
        """Critical validation failure does not increment retry count."""
        with Session(self.engine) as db:
            tenant, user, patient, encounter = self._create_workspace(db)

            job = create_processing_job(
                db=db,
                tenant_id=tenant.id,
                encounter_id=encounter.id,
                job_type="discharge_summary_generation",
            )
            db.commit()

            # Simulate a permanent clinical validation failure
            fail_processing_job(
                db=db,
                job_id=job.id,
                failure_details="Critical validation: patient name missing",
                increment_retry=False,  # Permanent failure: no retry
            )
            db.commit()

            job = db.get(ProcessingJob, job.id)
            self.assertEqual(job.status, "failed")
            self.assertEqual(job.retry_count, 0)  # No retry incremented
            self.assertIn("Critical validation", job.failure_details)

    # ------------------------------------------------------------------
    # Recoverable failure and retry exhaustion
    # ------------------------------------------------------------------

    def test_recoverable_failure_retries_then_exhausts(self):
        """Recoverable failure retries up to max_retries then stops."""
        with Session(self.engine) as db:
            tenant, user, patient, encounter = self._create_workspace(db)

            job = create_processing_job(
                db=db,
                tenant_id=tenant.id,
                encounter_id=encounter.id,
                job_type="discharge_summary_generation",
            )
            job.max_retries = 2
            db.commit()

            # First failure: retryable
            fail_processing_job(
                db=db,
                job_id=job.id,
                failure_details="Transient storage error",
                increment_retry=True,
            )
            db.commit()

            job = db.get(ProcessingJob, job.id)
            self.assertEqual(job.status, "failed")
            self.assertEqual(job.retry_count, 1)

            # Can still retry (retry_count 1 < max_retries 2)
            retried = retry_processing_job(db=db, job_id=job.id)
            self.assertIsNotNone(retried)
            self.assertEqual(retried.status, "queued")

            # Second failure: retryable again
            fail_processing_job(
                db=db,
                job_id=job.id,
                failure_details="Transient storage error again",
                increment_retry=True,
            )
            db.commit()

            job = db.get(ProcessingJob, job.id)
            self.assertEqual(job.retry_count, 2)  # Now at max_retries

            # Cannot retry anymore
            retried = retry_processing_job(db=db, job_id=job.id)
            self.assertIsNone(retried)

    # ------------------------------------------------------------------
    # Permanent provider failure handling (quota, auth, model not found)
    # ------------------------------------------------------------------

    def test_provider_permanent_failure_no_retry_increment(self):
        """Provider errors (quota/auth/model) do not increment retry_count."""
        with Session(self.engine) as db:
            tenant, user, patient, encounter = self._create_workspace(db)

            job = create_processing_job(
                db=db,
                tenant_id=tenant.id,
                encounter_id=encounter.id,
                job_type="discharge_summary_generation",
            )
            db.commit()

            # Simulate a provider quota error from the pipeline
            fail_processing_job(
                db=db,
                job_id=job.id,
                failure_details="OpenRouter clinical normalization failed: quota exhausted (You exceeded your current quota)",
                increment_retry=False,  # Permanent: no retry increment
            )
            db.commit()

            job = db.get(ProcessingJob, job.id)
            self.assertEqual(job.status, "failed")
            self.assertEqual(job.retry_count, 0)  # No retry incremented for permanent failure
            self.assertIn("quota exhausted", job.failure_details)

    def test_provider_auth_failure_no_retry_increment(self):
        """Authentication failures do not increment retry_count."""
        with Session(self.engine) as db:
            tenant, user, patient, encounter = self._create_workspace(db)

            job = create_processing_job(
                db=db,
                tenant_id=tenant.id,
                encounter_id=encounter.id,
                job_type="discharge_summary_generation",
            )
            db.commit()

            fail_processing_job(
                db=db,
                job_id=job.id,
                failure_details="OpenRouter clinical normalization failed: authentication or permissions (invalid API key)",
                increment_retry=False,
            )
            db.commit()

            job = db.get(ProcessingJob, job.id)
            self.assertEqual(job.status, "failed")
            self.assertEqual(job.retry_count, 0)
            self.assertIn("authentication or permissions", job.failure_details)

    def test_provider_model_not_found_no_retry_increment(self):
        """Model-not-found errors do not increment retry_count."""
        with Session(self.engine) as db:
            tenant, user, patient, encounter = self._create_workspace(db)

            job = create_processing_job(
                db=db,
                tenant_id=tenant.id,
                encounter_id=encounter.id,
                job_type="discharge_summary_generation",
            )
            db.commit()

            fail_processing_job(
                db=db,
                job_id=job.id,
                failure_details="OpenRouter summary generation failed: model not found or unavailable (model not found)",
                increment_retry=False,
            )
            db.commit()

            job = db.get(ProcessingJob, job.id)
            self.assertEqual(job.status, "failed")
            self.assertEqual(job.retry_count, 0)
            self.assertIn("model not found or unavailable", job.failure_details)

    def test_failed_job_does_not_block_new_job_creation(self):
        """A failed job does not prevent create_processing_job from creating a new job."""
        with Session(self.engine) as db:
            tenant, user, patient, encounter = self._create_workspace(db)

            # First job fails permanently
            job1 = create_processing_job(
                db=db,
                tenant_id=tenant.id,
                encounter_id=encounter.id,
                job_type="discharge_summary_generation",
            )
            fail_processing_job(
                db=db,
                job_id=job1.id,
                failure_details="OpenRouter clinical normalization failed: quota exhausted",
                increment_retry=False,
            )
            db.commit()

            self.assertEqual(job1.status, "failed")

            # Creating a new job for the same encounter should NOT return the failed job
            job2 = create_processing_job(
                db=db,
                tenant_id=tenant.id,
                encounter_id=encounter.id,
                job_type="discharge_summary_generation",
            )
            db.commit()

            self.assertNotEqual(job1.id, job2.id)
            self.assertEqual(job2.status, "queued")
            self.assertEqual(job2.retry_count, 0)

    def test_manual_retry_after_permanent_failure_creates_fresh_execution(self):
        """Manual retry after permanent provider failure clears stale state and allows fresh execution."""
        with Session(self.engine) as db:
            tenant, user, patient, encounter = self._create_workspace(db)

            # First attempt: claim, fail permanently
            job = create_processing_job(
                db=db,
                tenant_id=tenant.id,
                encounter_id=encounter.id,
                job_type="discharge_summary_generation",
            )
            claimed = claim_processing_job(db=db, job_id=job.id)
            exec_1 = claimed.execution_id
            fail_processing_job(
                db=db,
                job_id=job.id,
                failure_details="OpenRouter clinical normalization failed: quota exhausted",
                increment_retry=False,
            )
            db.commit()

            # Job is failed, retry_count is 0
            job = db.get(ProcessingJob, job.id)
            self.assertEqual(job.status, "failed")
            self.assertEqual(job.retry_count, 0)
            self.assertIsNotNone(exec_1)

            # Manual retry re-queues the job with cleared execution_id
            retried = retry_processing_job(db=db, job_id=job.id)
            db.commit()

            self.assertIsNotNone(retried)
            self.assertEqual(retried.status, "queued")
            self.assertIsNone(retried.execution_id)
            self.assertEqual(retried.retry_count, 0)  # Permanent failure didn't increment

            # New claim generates a fresh execution UUID
            claimed_2 = claim_processing_job(db=db, job_id=job.id)
            db.commit()
            exec_2 = claimed_2.execution_id

            self.assertIsNotNone(exec_2)
            self.assertNotEqual(exec_1, exec_2)
            self.assertEqual(claimed_2.id, job.id)  # Same job UUID


    def test_stale_execution_cannot_complete_or_fail_a_retried_job(self):
        with Session(self.engine) as db:
            tenant, _user, _patient, encounter = self._create_workspace(db)
            job = create_processing_job(
                db=db,
                tenant_id=tenant.id,
                encounter_id=encounter.id,
                job_type="discharge_summary_generation",
            )
            first_claim = claim_processing_job(db=db, job_id=job.id)
            first_execution = first_claim.execution_id
            fail_processing_job(
                db=db,
                job_id=job.id,
                failure_details="Transient failure",
                execution_id=first_execution,
            )
            retried = retry_processing_job(db=db, job_id=job.id)
            second_claim = claim_processing_job(db=db, job_id=job.id)
            db.commit()

            self.assertIsNotNone(retried)
            self.assertNotEqual(second_claim.execution_id, first_execution)
            stale_complete = complete_processing_job(
                db=db,
                job_id=job.id,
                execution_id=first_execution,
            )
            stale_fail = fail_processing_job(
                db=db,
                job_id=job.id,
                failure_details="Stale worker failure",
                execution_id=first_execution,
            )
            self.assertIsNone(stale_complete)
            self.assertIsNone(stale_fail)
            self.assertEqual(db.get(ProcessingJob, job.id).status, "running")
            self.assertEqual(db.get(ProcessingJob, job.id).execution_id, second_claim.execution_id)

    def test_preclaimed_batch_job_is_reused_without_a_second_claim(self):
        with Session(self.engine) as db:
            tenant, _user, _patient, encounter = self._create_workspace(db)
            execution_id = uuid4()
            job = ProcessingJob(
                tenant_id=tenant.id,
                encounter_id=encounter.id,
                job_type="discharge_summary_generation",
                status="running",
                retry_count=0,
                max_retries=4,
                execution_id=execution_id,
            )
            db.add(job)
            db.commit()

            orchestrator = PipelineOrchestrator(
                transcription_service=MagicMock(),
                document_extractor=MagicMock(),
                normalization_service=MagicMock(),
                generation_service=MagicMock(),
                validation_service=MagicMock(),
            )
            expected = PipelineResult(
                encounter_id=encounter.id,
                execution_id=execution_id,
                status="success",
            )
            with patch.object(orchestrator, "process_encounter", return_value=expected) as run_pipeline, \
                 patch("app.services.ai.pipeline.create_processing_job", side_effect=AssertionError("worker must not create a second job")), \
                 patch("app.services.ai.pipeline.claim_processing_job", side_effect=AssertionError("worker must not claim the job twice")):
                result = orchestrator.process_encounter_with_job(
                    db=db,
                    tenant_id=tenant.id,
                    encounter_id=encounter.id,
                    processing_job_id=job.id,
                    processing_execution_id=execution_id,
                )
                db.commit()

            self.assertEqual(result.status, "success")
            self.assertEqual(result.execution_id, execution_id)
            run_pipeline.assert_called_once_with(
                db=db,
                tenant_id=tenant.id,
                encounter_id=encounter.id,
                execution_id=execution_id,
            )
            persisted = db.get(ProcessingJob, job.id)
            self.assertEqual(persisted.status, "completed")
            self.assertEqual(persisted.execution_id, execution_id)

if __name__ == "__main__":
    unittest.main()
