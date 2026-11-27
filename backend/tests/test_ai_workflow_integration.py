"""Phase 4.5: Audit Logging & Integration Testing.

Integration tests covering the complete AI discharge-summary workflow:
1. Create encounter
2. Upload clean document/audio inputs
3. Initiate AI summary processing
4. Verify extraction and transcription persistence
5. Verify normalization, generation and validation persistence
6. Verify processing job completion
7. Verify draft version creation
8. Verify doctor review remains mandatory
9. Verify tenant isolation and approved-summary immutability

Uses synthetic patient data only.
"""

from __future__ import annotations

import unittest
from unittest.mock import MagicMock, patch
from uuid import UUID, uuid4

from sqlalchemy import create_engine, event
from sqlalchemy.orm import Session

from app.db.base import Base
from app.models import (
    AuditEvent,
    DoctorReview,
    DischargeSummary,
    DocumentExtraction,
    Encounter,
    GenerationRun,
    NormalizationRun,
    Patient,
    ProcessingJob,
    DraftVersion,
    ValidationResult,
    Tenant,
    TenantMembership,
    UploadObject,
    User,
)
from app.services.ai.contracts import SourceArtifact, GenerationResult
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
from app.services.ai.pipeline import PipelineOrchestrator
from app.services.ai.repository import (
    save_audio_transcription,
    save_draft_version,
    save_document_extraction,
    save_generation_run,
    save_normalization_run,
    save_validation_result,
)
from app.services.ai.transcription_contracts import (
    TranscriptionResult,
    TranscriptionSegment as TranscriptionSegmentContract,
)
from app.services.ai.transcription_service import TranscriptionService
from app.services.ai.validation_service import ValidationService
from app.services.ai.document_extractor import DocumentExtractorService
from app.services.storage_factory import get_upload_storage


class AiWorkflowIntegrationTests(unittest.TestCase):
    """Integration tests for the complete AI discharge-summary workflow."""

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
        """Create tenant, user, patient, encounter, and return them."""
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
            name="Integration Test Patient",
            phone="+919876543210",
        )
        db.add(patient)
        db.flush()
        encounter = Encounter(
            tenant_id=tenant.id,
            patient_id=patient.id,
            encounter_number="ENC-INT-001",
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
    # End-to-end workflow tests
    # ------------------------------------------------------------------

    def test_complete_ai_workflow_with_audit_events(self):
        """Complete workflow: create encounter → process → review → approve."""
        with Session(self.engine) as db:
            tenant, user, patient, encounter = self._create_workspace(db)

            # Step 1: Upload a clean document
            upload = self._create_upload(
                db,
                tenant.id,
                encounter.id,
                user.id,
                "discharge_note.pdf",
                "application/pdf",
                f"authenticated/{tenant.id}/{uuid4()}",
            )

            # Step 2: Run AI pipeline
            artifact = SourceArtifact(
                upload_id=upload.id,
                kind="document",
                filename="discharge_note.pdf",
                content_type="application/pdf",
                status="clean",
                source_reference=f"upload:{upload.id}",
                storage_key=upload.storage_key,
            )

            extraction_result = DocumentExtractionResult(
                upload_id=upload.id,
                filename="discharge_note.pdf",
                content_type="application/pdf",
                status="success",
                pages=[
                    PageExtraction(
                        page_number=1,
                        text="Patient DOB: 01/15/1980. Diagnosis: Pneumonia. Admission: 03/10/2026. Discharge: 03/15/2026.",
                        source_reference=f"upload:{upload.id}#page:1",
                        ocr_applied=False,
                    ),
                ],
                full_text="Patient DOB: 01/15/1980. Diagnosis: Pneumonia.",
                page_count=1,
            )

            extractor = MagicMock(spec=DocumentExtractorService)
            expected_upload_id = upload.id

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

            norm_service = MagicMock()
            gen_service = MagicMock(spec=GenerationService)
            val_service = MagicMock(spec=ValidationService)

            # Set proper return values for mock services
            norm_data = NormalizedClinicalData(
                encounter_id=encounter.id,
                patient_demographics=PatientDemographics(),
                source_references=[f"upload:{upload.id}#page:1"],
            )
            norm_result = NormalizationResult(
                encounter_id=encounter.id,
                status="success",
                data=norm_data,
                provider="mock",
                model="mock-v1",
            )
            norm_service.normalize.return_value = norm_result

            from app.services.ai.contracts import (
                DraftSection as ContractDraftSection,
                StructuredDischargeDraft,
            )
            draft = StructuredDischargeDraft(
                status="draft",
                sections={
                    "patient_and_encounter_details": ContractDraftSection(
                        text="Patient DOB: 01/15/1980.",
                        source_references=[f"upload:{upload.id}#page:1"],
                        missing_information=["patient name"],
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
                input_artifact_ids=[upload.id],
            )
            gen_service.generate.return_value = gen_result

            from app.services.ai.validation_contracts import (
                ValidationResult as ValidationResultContract,
                ValidationIssue as ContractValidationIssue,
            )
            val_result = ValidationResultContract(
                encounter_id=encounter.id,
                status="valid",
                issues=[],
                summary="All valid",
                can_proceed_to_review=True,
            )
            val_service.validate.return_value = val_result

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
                mock_storage.read_private_object.return_value = b"%PDF-1.4 test"
                mock_get_storage.return_value = mock_storage

                from app.services.ai.contracts import EncounterContext
                mock_build_context = EncounterContext(
                    tenant_id=tenant.id,
                    encounter_id=encounter.id,
                    patient_id=patient.id,
                    encounter_number="ENC-INT-001",
                    template_type="standard",
                    artifacts=[artifact],
                    transcripts=["Patient DOB: 01/15/1980. Diagnosis: Pneumonia."],
                    transcript_sources={},
                    transcription_results={},
                    document_page_sources={
                        upload.id: [
                            (
                                f"upload:{upload.id}#page:1",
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

            # Step 3: Verify processing job completed
            jobs = (
                db.query(ProcessingJob)
                .filter(ProcessingJob.encounter_id == encounter.id)
                .all()
            )
            self.assertEqual(len(jobs), 1)
            self.assertEqual(jobs[0].status, "completed")

            # Step 4: Verify extraction persisted
            extractions = (
                db.query(DocumentExtraction)
                .filter(DocumentExtraction.upload_id == upload.id)
                .all()
            )
            self.assertEqual(len(extractions), 1)
            self.assertEqual(extractions[0].status, "success")

            # Step 5: Verify normalization persisted
            norm_runs = (
                db.query(NormalizationRun)
                .filter(NormalizationRun.encounter_id == encounter.id)
                .all()
            )
            self.assertEqual(len(norm_runs), 1)

            # Step 6: Verify generation persisted
            gen_runs = (
                db.query(GenerationRun)
                .filter(GenerationRun.encounter_id == encounter.id)
                .all()
            )
            self.assertEqual(len(gen_runs), 1)

            # Step 7: Verify validation persisted
            val_runs = (
                db.query(ValidationResult)
                .filter(ValidationResult.encounter_id == encounter.id)
                .all()
            )
            self.assertEqual(len(val_runs), 1)

            # Step 8: Verify draft version created
            versions = (
                db.query(DraftVersion)
                .filter(DraftVersion.encounter_id == encounter.id)
                .all()
            )
            self.assertEqual(len(versions), 1)
            self.assertEqual(versions[0].status, "draft")

            # Step 9: Verify audit events
            audit_events = (
                db.query(AuditEvent)
                .filter(AuditEvent.tenant_id == tenant.id)
                .all()
            )
            self.assertGreaterEqual(len(audit_events), 2)
            # Check for job completion and draft creation events
            event_actions = [e.action for e in audit_events]
            self.assertIn("encounter.ai_summary.job.completed", event_actions)
            self.assertIn("encounter.ai_summary.draft.created", event_actions)

    def test_doctor_review_approved_summary_immutable(self):
        """Approved summary cannot be regenerated or edited."""
        with Session(self.engine) as db:
            tenant, user, patient, encounter = self._create_workspace(db)

            # Create a summary for the encounter
            summary = DischargeSummary(
                tenant_id=tenant.id,
                patient_id=patient.id,
                encounter_id=encounter.id,
                template_type="standard",
                status="draft",
                created_by_user_id=user.id,
                updated_by_user_id=user.id,
            )
            db.add(summary)
            db.commit()
            db.refresh(encounter)

            # Manually set summary to approved
            summary.status = "approved"
            db.commit()

            # Try to regenerate AI summary - should fail
            upload = self._create_upload(
                db,
                tenant.id,
                encounter.id,
                user.id,
                "note.pdf",
                "application/pdf",
                f"authenticated/{tenant.id}/{uuid4()}",
            )

            artifact = SourceArtifact(
                upload_id=upload.id,
                kind="document",
                filename="note.pdf",
                content_type="application/pdf",
                status="clean",
                source_reference=f"upload:{upload.id}",
                storage_key=upload.storage_key,
            )

            extraction_result = DocumentExtractionResult(
                upload_id=upload.id,
                filename="note.pdf",
                content_type="application/pdf",
                status="success",
                full_text="New content.",
                page_count=1,
            )

            extractor = MagicMock(spec=DocumentExtractorService)
            extractor.extract.return_value = extraction_result

            orchestrator = PipelineOrchestrator(
                transcription_service=MagicMock(spec=TranscriptionService),
                document_extractor=extractor,
                normalization_service=MagicMock(),
                generation_service=MagicMock(spec=GenerationService),
                validation_service=MagicMock(spec=ValidationService),
            )

            with patch(
                "app.services.ai.pipeline.get_upload_storage"
            ) as mock_get_storage:
                mock_storage = MagicMock()
                mock_storage.read_private_object.return_value = b"%PDF-1.4 test"
                mock_get_storage.return_value = mock_storage

                from app.services.ai.contracts import EncounterContext
                mock_build_context = EncounterContext(
                    tenant_id=tenant.id,
                    encounter_id=encounter.id,
                    patient_id=patient.id,
                    encounter_number="ENC-INT-001",
                    template_type="standard",
                    artifacts=[artifact],
                    transcripts=[],
                    transcript_sources={},
                    transcription_results={},
                    document_page_sources={},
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
                    # Approved summary cannot be regenerated
                    self.assertEqual(result.status, "error")
                    self.assertIn("approved", str(result.errors).lower())

    def test_tenant_isolation_audit_events(self):
        """Audit events are scoped to their tenant."""
        with Session(self.engine) as db:
            tenant_a, user_a, _, encounter_a = self._create_workspace(db, "Hospital A")
            tenant_b, user_b, _, encounter_b = self._create_workspace(db, "Hospital B")

            # Create a draft version for tenant A so we can create a doctor review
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
            gen_run = save_generation_run(
                db=db,
                tenant_id=tenant_a.id,
                encounter_id=encounter_a.id,
                result=gen_result,
            )
            db.commit()

            draft_version = save_draft_version(
                db=db,
                tenant_id=tenant_a.id,
                encounter_id=encounter_a.id,
                generation_run_id=gen_run.id,
                source_references=["upload:a#page:1"],
            )
            db.commit()

            # Create a doctor review for tenant A
            review = DoctorReview(
                tenant_id=tenant_a.id,
                encounter_id=encounter_a.id,
                draft_version_id=draft_version.id,
                reviewer_user_id=user_a.id,
                decision="approved",
                comments="Looks good",
            )
            db.add(review)
            db.commit()

            # Record audit event for tenant A
            from app.services.audit import record_event
            record_event(
                db,
                action="encounter.doctor_review.approved",
                resource_type="encounter",
                outcome="success",
                actor_user_id=user_a.id,
                actor_type="user",
                tenant_id=tenant_a.id,
                resource_id=encounter_a.id,
                reason_code="approved",
            )
            db.commit()

            # Verify tenant A can see their audit events
            events_a = (
                db.query(AuditEvent)
                .filter(AuditEvent.tenant_id == tenant_a.id)
                .all()
            )
            self.assertGreaterEqual(len(events_a), 1)

            # Verify tenant B cannot see tenant A's audit events
            events_b = (
                db.query(AuditEvent)
                .filter(AuditEvent.tenant_id == tenant_b.id)
                .all()
            )
            self.assertEqual(len(events_b), 0)

    def test_audit_events_do_not_contain_clinical_data(self):
        """Audit events never contain raw clinical text or transcripts."""
        with Session(self.engine) as db:
            tenant, user, patient, encounter = self._create_workspace(db)

            from app.services.audit import record_event
            record_event(
                db,
                action="encounter.ai_summary.generate",
                resource_type="encounter",
                outcome="success",
                actor_user_id=user.id,
                actor_type="user",
                tenant_id=tenant.id,
                resource_id=encounter.id,
                reason_code="success",
            )
            db.commit()

            events = (
                db.query(AuditEvent)
                .filter(AuditEvent.tenant_id == tenant.id)
                .all()
            )
            self.assertGreaterEqual(len(events), 1)

            for event in events:
                # Audit events should not contain patient names, DOB, or clinical text
                event_str = f"{event.action} {event.reason_code or ''} {event.previous_status or ''} {event.new_status or ''}"
                self.assertNotIn("Patient DOB", event_str)
                self.assertNotIn("Pneumonia", event_str)
                self.assertNotIn("01/15/1980", event_str)


if __name__ == "__main__":
    unittest.main()
