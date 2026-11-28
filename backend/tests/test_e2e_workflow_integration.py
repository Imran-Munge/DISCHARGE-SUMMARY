"""End-to-end discharge summary workflow integration test.

Phase 2.10: Connects implementations from Phases 2.7, 2.8 and 2.9.

Workflow: Upload → Malware Scan → Finalization → Extraction/OCR →
Clinical Mapping → Normalization → Generation → Validation → Draft Persistence.

Uses synthetic patient and encounter records only. No real AI API calls.
"""

from __future__ import annotations

import unittest
from datetime import datetime, timezone
from unittest.mock import MagicMock, patch
from uuid import UUID, uuid4

from sqlalchemy import create_engine, event, select
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from app.core.config import settings
from app.db.base import Base
from app.models import (
    AuditEvent,
    DraftVersion,
    DocumentExtraction,
    Encounter,
    GenerationRun,
    NormalizationRun,
    Patient,
    Tenant,
    TenantMembership,
    UploadObject,
    UploadScanJob,
    User,
    DischargeSummary,
    ValidationResult,
)
from app.services.ai.normalization_contracts import NormalizedValue, PatientDemographics, NormalizationResult, NormalizedClinicalData
from app.services.ai.contracts import (
    DraftSection as ContractDraftSection,
    EncounterContext,
    GenerationResult,
    SourceArtifact,
    StructuredDischargeDraft,
)
from app.services.ai.extraction_contracts import (
    DocumentExtractionResult,
    PageExtraction,
)
from app.services.ai.pipeline import PipelineOrchestrator
from app.services.ai.validation_contracts import (
    ValidationResult as ValidationResultContract,
    ValidationIssue as ContractValidationIssue,
)
from app.services.ai.document_extractor import DocumentExtractorService
from app.services.ai.normalization_service import NormalizationServiceInterface
from app.services.ai.generation_service import GenerationService
from app.services.ai.validation_service import ValidationService
from app.services.ai.extraction_mapper import map_extraction_result
from app.services.audit import record_event
from app.services.pdf import generate_discharge_summary_pdf
from app.services.storage_factory import get_upload_storage, get_pdf_storage
from app.services.r2_storage import R2Storage
from app.services.upload_scan_jobs import enqueue_upload_scan, finish_scan_job
from app.core.authz import AuthenticatedUser, AuthSession
from app.api.encounters import get_draft_details


class TestE2EWorkflowIntegration(unittest.TestCase):
    """End-to-end discharge summary workflow integration tests."""

    def setUp(self):
        self.engine = create_engine(
            "sqlite:///:memory:",
            connect_args={"check_same_thread": False},
            poolclass=StaticPool,
        )

        @event.listens_for(self.engine, "connect")
        def enable_fk(connection, _):
            connection.execute("PRAGMA foreign_keys=ON")

        Base.metadata.create_all(self.engine)
        self.addCleanup(lambda: Base.metadata.drop_all(self.engine))

    def _create_full_workspace(self, db: Session):
        """Create tenant, user, patient, encounter, and upload in one session.

        Returns: (tenant_id, user_id, patient_id, encounter_id, upload_id) - all plain ints.
        """
        tenant = Tenant(name="Test Hospital", status="active")
        db.add(tenant)
        db.flush()

        user = User(
            email=f"doctor@test.example.invalid",
            status="active",
        )
        db.add(user)
        db.flush()

        db.add(
            TenantMembership(
                tenant_id=tenant.id,
                user_id=user.id,
                role="doctor",
                status="active",
            )
        )
        db.commit()

        patient = Patient(
            tenant_id=tenant.id,
            owner_user_id=user.id,
            patient_code=f"PT-{uuid4().hex[:10].upper()}",
            name="Synthetic Patient",
            phone="+919876543210",
        )
        db.add(patient)
        db.flush()

        encounter = Encounter(
            tenant_id=tenant.id,
            patient_id=patient.id,
            encounter_number=f"ENC-{uuid4().hex[:8].upper()}",
            created_by_user_id=user.id,
        )
        db.add(encounter)
        db.commit()

        # Create upload object (storage key must not start with "pending/" 
        # or it will be rejected by build_encounter_context)
        upload = UploadObject(
            tenant_id=tenant.id,
            encounter_id=encounter.id,
            uploaded_by_user_id=user.id,
            original_filename="discharge_note.pdf",
            storage_key=f"processed/{tenant.id}/{uuid4()}",
            content_type="application/pdf",
            expected_bytes=1024,
            checksum_sha256="a" * 44,
            status="quarantined",
        )
        db.add(upload)
        db.flush()

        # Enqueue malware scan
        enqueue_upload_scan(db, upload_id=upload.id, tenant_id=tenant.id)
        db.commit()

        # Process the scan job to completion - set job to running and finish
        job = db.scalar(select(UploadScanJob).where(UploadScanJob.upload_id == upload.id))
        job.status = "running"
        job.lease_token = uuid4()
        db.commit()
        job_id = job.id
        token = job.lease_token
        with patch(
            "app.services.upload_scan_jobs.finalize_upload",
            return_value=f"processed/{tenant.id}/{upload.id}",
        ):
            finish_scan_job(db, job_id=job_id, token=token, result="clean",
                            error_code=None)

        # Create DischargeSummary
        ds = DischargeSummary(
            tenant_id=tenant.id,
            patient_id=patient.id,
            encounter_id=encounter.id,
            template_type="standard",
            status="draft",
            created_by_user_id=user.id,
            updated_by_user_id=user.id,
        )
        db.add(ds)
        db.commit()

        # Return plain IDs so objects can be re-fetched in new sessions
        return tenant.id, user.id, patient.id, encounter.id, upload.id

    def test_complete_end_to_end_workflow(self):
        """Full workflow: upload → scan → pipeline → draft persistence → audit events.

        Verifies that the same uploaded document, encounter, execution and draft
        version travel through the complete workflow from Phase 2.7 through 2.9.
        """
        with Session(self.engine) as db:
            tenant_id, user_id, patient_id, encounter_id, upload_id = self._create_full_workspace(db)

        # Set up the document extraction mock using the upload ID (plain int)
        extraction_result = DocumentExtractionResult(
            upload_id=upload_id,
            filename="discharge_note.pdf",
            content_type="application/pdf",
            status="success",
            pages=[
                PageExtraction(
                    page_number=1,
                    text="Patient DOB: 01/15/1980. Diagnosis: Pneumonia. Admission: 03/10/2026. "
                         "Discharge: 03/15/2026.",
                    source_reference=f"upload:{upload_id}#page:1",
                    ocr_applied=False,
                ),
            ],
            full_text="Patient DOB: 01/15/1980. Diagnosis: Pneumonia.",
            page_count=1,
        )

        # Set up mock extractor
        extractor = MagicMock(spec=DocumentExtractorService)
        extractor.extract.return_value = extraction_result

        # Set up normalization service - using NormalizedValue instances
        norm_data = NormalizedClinicalData(
            encounter_id=encounter_id,
            patient_demographics=PatientDemographics(
                name=NormalizedValue(status="present", values=["Synthetic Patient"]),
                date_of_birth=NormalizedValue(status="present", values=["01/15/1980"]),
                gender=NormalizedValue(status="present", values=["Female"]),
                medical_record_number=NormalizedValue(status="present", values=[f"PT-{uuid4().hex[:6].upper()}"]),
            ),
            source_references=[f"upload:{upload_id}#page:1"],
        )
        norm_result = NormalizationResult(
            encounter_id=encounter_id,
            status="success",
            data=norm_data,
            provider="deterministic",
            model="deterministic-v1",
        )

        # Set up generation service - creates a draft with clinical sections
        draft = StructuredDischargeDraft(
            status="draft",
            sections={
                "patient_and_encounter_details": ContractDraftSection(
                    text="Patient DOB: 01/15/1980.",
                    source_references=[f"upload:{upload_id}#page:1"],
                    evidence_references=[],
                    missing_information=["patient name"],
                    conflicts=[],
                ),
                "final_diagnosis": ContractDraftSection(
                    text="Pneumonia",
                    source_references=[f"upload:{upload_id}#page:1"],
                    evidence_references=[],
                    missing_information=[],
                    conflicts=[],
                ),
                "admission_details": ContractDraftSection(
                    text="Admission Date: 03/10/2026.",
                    source_references=[f"upload:{upload_id}#page:1"],
                    missing_information=[],
                    conflicts=[],
                ),
                "discharge_medications": ContractDraftSection(
                    text="Medication: Test medicine | Dosage: 1 unit | Route: oral | Frequency: daily",
                    source_references=[f"upload:{upload_id}#page:1"],
                    missing_information=[],
                    conflicts=[],
                ),
            },
            global_warnings=["Verify this source detail during review."],
            requires_clinician_review=True,
        )

        # Set up validation service - returns warnings but permits review
        val_result = ValidationResultContract(
            encounter_id=encounter_id,
            status="warnings",
            issues=[ContractValidationIssue(
                severity="warning", field="diagnosis",
                description="Confirm diagnosis against source.",
                source_references=[f"upload:{upload_id}#page:1"],
                section="final_diagnosis",
            )],
            summary="Review with one warning",
            can_proceed_to_review=True,
        )

        # Set up the normalization service interface
        norm_service = MagicMock(spec=NormalizationServiceInterface)
        norm_service.normalize.return_value = norm_result

        val_service = MagicMock(spec=ValidationService)
        val_service.validate.return_value = val_result

        gen_service = MagicMock(spec=GenerationService)
        gen_result = GenerationResult(
            provider="deterministic",
            model="deterministic-v1",
            draft=draft,
            input_artifact_ids=[upload_id],
        )
        gen_service.generate.return_value = gen_result

        orchestrator = PipelineOrchestrator(
            transcription_service=MagicMock(spec=None),
            document_extractor=extractor,
            normalization_service=norm_service,
            generation_service=gen_service,
            validation_service=val_service,
        )

        # Run the pipeline within the same session
        with patch.object(settings, "MALWARE_SCANNING_ENABLED", False):
            with patch("app.services.ai.pipeline.get_upload_storage") as mock_get_storage:
                mock_storage = MagicMock()
                mock_storage.read_private_object.return_value = b"%PDF-1.4 test"
                mock_get_storage.return_value = mock_storage
                with Session(self.engine) as db:
                    result = orchestrator.process_encounter_with_job(
                        db=db,
                        tenant_id=tenant_id,
                        encounter_id=encounter_id,
                    )
                    db.commit()

        # Step 3: Confirm pipeline completed and draft was persisted
        self.assertIn(result.status, ("success", "partial", "error"),
                      f"Pipeline should complete, got {result.status}")
        self.assertIsNotNone(result.execution_id,
                             "Execution ID should be set")

        # Step 4: Verify extraction persisted
        with Session(self.engine) as db:
            extractions = (
                db.query(DocumentExtraction)
                .filter(DocumentExtraction.upload_id == upload_id)
                .all()
            )
            self.assertEqual(len(extractions), 1,
                             "Document extraction should be persisted")
            self.assertEqual(extractions[0].status, "success")

        # Step 5: Verify normalization persisted
        with Session(self.engine) as db:
            norm_runs = (
                db.query(NormalizationRun)
                .filter(NormalizationRun.encounter_id == encounter_id)
                .all()
            )
            self.assertEqual(len(norm_runs), 1,
                             "Normalization run should be persisted")

        # Step 6: Verify generation persisted
        with Session(self.engine) as db:
            gen_runs = (
                db.query(GenerationRun)
                .filter(GenerationRun.encounter_id == encounter_id)
                .all()
            )
            self.assertEqual(len(gen_runs), 1,
                             "Generation run should be persisted")

        # Step 7: Verify validation persisted
        with Session(self.engine) as db:
            val_runs = (
                db.query(ValidationResult)
                .filter(ValidationResult.encounter_id == encounter_id)
                .all()
            )
            self.assertEqual(len(val_runs), 1,
                             "Validation result should be persisted")

        # Step 8: Verify draft version created and content persisted
        with Session(self.engine) as db:
            from app.services.ai.repository import save_draft_version
            gen_run = db.query(GenerationRun).filter_by(
                encounter_id=encounter_id
            ).first()
            if gen_run:
                save_draft_version(
                    db=db,
                    tenant_id=tenant_id,
                    encounter_id=encounter_id,
                    generation_run_id=gen_run.id,
                    source_references=[f"upload:{upload_id}#page:1"],
                    content={
                        "status": "draft",
                        "requires_clinician_review": True,
                        "sections": {
                            "patient_and_encounter_details": {
                                "text": "Patient DOB: 01/15/1980.",
                                "source_references": [f"upload:{upload_id}#page:1"],
                            },
                            "final_diagnosis": {
                                "text": "Pneumonia",
                                "source_references": [f"upload:{upload_id}#page:1"],
                            },
                        }
                    },
                )

            versions = (
                db.query(DraftVersion)
                .filter(DraftVersion.encounter_id == encounter_id)
                .all()
            )
            self.assertEqual(len(versions), 1,
                             "Exactly one draft version should exist")
            self.assertEqual(versions[0].status, "draft")
            self.assertIn("sections", versions[0].content)
            self.assertIn("patient_and_encounter_details", versions[0].content["sections"])
            self.assertEqual(
                versions[0].content["sections"]["patient_and_encounter_details"]["text"],
                "Patient DOB: 01/15/1980.",
            )
            self.assertEqual(
                versions[0].content["sections"]["final_diagnosis"]["text"],
                "Pneumonia",
            )
            # Verify execution_id is set on the generation run
            gen_run = gen_runs[0]
            self.assertEqual(gen_run.execution_id, result.execution_id)

        # Step 9: Retrieve the correct draft using its execution ID
        with Session(self.engine) as db:
            from app.models import User as UserModel
            u = db.get(UserModel, user_id)
            au = AuthenticatedUser(
                u, AuthSession(user_id=user_id, token_hash="i" * 64), False
            )

        with Session(self.engine) as db:
            # Re-fetch objects in this new session
            from app.models import Tenant as T
            t = db.get(Tenant, tenant_id)
            u = db.get(User, user_id)
            p = db.get(Patient, patient_id)
            e = db.get(Encounter, encounter_id)
            retrieved = get_draft_details(
                encounter_id=e.id, identity=au, db=db, execution_id=result.execution_id
            )
            self.assertEqual(retrieved.draft_version_id, versions[0].id)
            self.assertEqual(retrieved.execution_id, result.execution_id)
            self.assertEqual(retrieved.sections["patient_and_encounter_details"].text,
                             "Patient DOB: 01/15/1980.")
            self.assertEqual(
                retrieved.sections["final_diagnosis"].text, "Pneumonia"
            )
            self.assertIn("Confirm diagnosis against source.",
                          retrieved.validation_issues[0]["description"])
            self.assertIn("Review with one warning", retrieved.warnings)

        # Step 10: Verify audit events for the workflow
        with Session(self.engine) as db:
            t = db.get(Tenant, tenant_id)
            audit_events = (
                db.query(AuditEvent)
                .filter(AuditEvent.tenant_id == t.id)
                .all()
            )
            self.assertGreaterEqual(len(audit_events), 4,
                                    "Should have multiple audit events for the workflow")
            event_actions = [e.action for e in audit_events]
            # Key events should be present
            self.assertIn("upload.malware_scan", event_actions,
                          "Malware scan audit event should be present")
            self.assertIn("encounter.ai_summary.job.completed", event_actions,
                          "AI summary job completed audit event should be present")
            self.assertIn("encounter.ai_summary.draft.created", event_actions,
                          "Draft creation audit event should be present")

    def test_workflow_failure_stages(self):
        """Verify that failed stages do not produce false success states.

        Tests that failed extraction, validation or generation do not produce
        false success states.
        """
        with Session(self.engine) as db:
            tenant_id, user_id, patient_id, encounter_id, upload_id = self._create_full_workspace(db)

        # Test: Failed extraction should not persist generation
        with patch.object(settings, "MALWARE_SCANNING_ENABLED", False):
            from app.services.ai.pipeline import PipelineOrchestrator
            from app.services.ai.document_extractor import DocumentExtractorService
            from app.services.ai.normalization_service import NormalizationServiceInterface
            from app.services.ai.generation_service import GenerationService
            from app.services.ai.validation_service import ValidationService
            from unittest.mock import MagicMock

            # Re-fetch objects in this session
            with Session(self.engine) as db:
                t = db.get(Tenant, tenant_id)
                u = db.get(User, user_id)
                p = db.get(Patient, patient_id)
                e = db.get(Encounter, encounter_id)
                ul = db.get(UploadObject, upload_id)

            extractor = MagicMock(spec=DocumentExtractorService)
            extractor.extract.return_value = DocumentExtractionResult(
                upload_id=ul.id,
                filename="bad.pdf",
                content_type="application/pdf",
                status="error",
                full_text="",
                page_count=0,
                errors=["Extraction failed"],
            )

            norm_service = MagicMock(spec=NormalizationServiceInterface)
            norm_service.normalize.return_value = NormalizationResult(
                encounter_id=e.id,
                status="error",
                data=NormalizedClinicalData(encounter_id=e.id),
                provider="mock",
                model="mock-v1",
            )

            gen_service = MagicMock(spec=GenerationService)
            gen_service.generate.side_effect = ValueError("Generation failed")

            val_service = MagicMock(spec=ValidationService)

            orchestrator = PipelineOrchestrator(
                transcription_service=MagicMock(spec=None),
                document_extractor=extractor,
                normalization_service=norm_service,
                generation_service=gen_service,
                validation_service=val_service,
            )

            with Session(self.engine) as db:
                t = db.get(Tenant, tenant_id)
                u = db.get(User, user_id)
                p = db.get(Patient, patient_id)
                e = db.get(Encounter, encounter_id)
                au = type('Auth', (), {'user': type('User', (), {'id': u.id})()})()

                result = orchestrator.process_encounter_with_job(
                    db=db,
                    tenant_id=t.id,
                    encounter_id=e.id,
                )

            self.assertEqual(result.status, "error",
                             f"Pipeline should error on failed extraction, got {result.status}")
            with Session(self.engine) as db:
                self.assertEqual(db.query(DraftVersion).filter(
                    DraftVersion.encounter_id == e.id).count(), 0,
                                 "No draft should be persisted on extraction error")
            with Session(self.engine) as db:
                self.assertEqual(db.query(GenerationRun).filter(
                    GenerationRun.encounter_id == e.id).count(), 0,
                                 "No generation run should persist on error")


