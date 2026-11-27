import unittest
from unittest.mock import MagicMock, patch
from uuid import UUID, uuid4

from sqlalchemy import create_engine, event
from sqlalchemy.orm import Session

from app.api.encounters import generate_ai_summary
from app.core.authz import AuthenticatedUser
from app.db.base import Base
from app.models import (
    AuthSession,
    AuditEvent,
    DischargeSummary,
    Encounter,
    Patient,
    Tenant,
    TenantMembership,
    UploadObject,
    User,
)
from app.schemas.ai_pipeline import PipelineResponse, map_pipeline_result
from app.services.ai.dependencies import (
    get_document_extractor,
    get_generation_service,
    get_normalization_service,
    get_pipeline_orchestrator,
    get_transcription_service,
    get_validation_service,
    _reset_env,
)
from app.services.ai.document_extractor import DocumentExtractorService
from app.services.ai.generation_service import GenerationService
from app.services.ai.normalization_service import MockNormalizationService
from app.services.ai.pipeline import PipelineOrchestrator
from app.services.ai.transcription_service import TranscriptionService
from app.services.ai.validation_service import ValidationService
from app.services.storage import StorageUnavailable
from app.services.storage_factory import get_upload_storage


class AiPipelineDependencyTests(unittest.TestCase):
    """Tests for the dependency-injection factory functions."""

    def test_get_transcription_service(self):
        service = get_transcription_service()
        self.assertIsInstance(service, TranscriptionService)

    def test_get_document_extractor(self):
        extractor = get_document_extractor()
        self.assertIsInstance(extractor, DocumentExtractorService)

    def test_get_normalization_service(self):
        _reset_env()
        service = get_normalization_service()
        self.assertIsInstance(service, MockNormalizationService)

    def test_get_generation_service(self):
        _reset_env()
        service = get_generation_service()
        self.assertIsInstance(service, GenerationService)

    def test_get_validation_service(self):
        service = get_validation_service()
        self.assertIsInstance(service, ValidationService)

    def test_get_pipeline_orchestrator_defaults(self):
        _reset_env()
        orchestrator = get_pipeline_orchestrator()
        self.assertIsInstance(orchestrator, PipelineOrchestrator)
        self.assertIsInstance(orchestrator.transcription_service, TranscriptionService)
        self.assertIsInstance(orchestrator.document_extractor, DocumentExtractorService)
        self.assertIsInstance(orchestrator.normalization_service, MockNormalizationService)
        self.assertIsInstance(orchestrator.generation_service, GenerationService)
        self.assertIsInstance(orchestrator.validation_service, ValidationService)

    def test_get_pipeline_orchestrator_with_overrides(self):
        custom_extractor = DocumentExtractorService()
        orchestrator = get_pipeline_orchestrator(document_extractor=custom_extractor)
        self.assertIs(orchestrator.document_extractor, custom_extractor)

    def test_map_pipeline_result_returns_pipeline_response(self):
        from app.services.ai.pipeline import PipelineResult

        result = PipelineResult(encounter_id=uuid4(), status="success")
        response = map_pipeline_result(result)
        self.assertIsInstance(response, PipelineResponse)
        self.assertEqual(response.encounter_id, result.encounter_id)
        self.assertEqual(response.status, "success")
        self.assertEqual(response.draft, None)
        self.assertEqual(response.validation_issues, [])
        self.assertEqual(response.validation_can_proceed_to_review, False)
        self.assertEqual(response.warnings, [])
        self.assertEqual(response.errors, [])

    def test_map_pipeline_result_with_valid_execution_id(self):
        from app.services.ai.pipeline import PipelineResult

        execution_id = uuid4()
        result = PipelineResult(encounter_id=uuid4(), execution_id=execution_id, status="success")
        response = map_pipeline_result(result)
        self.assertEqual(response.execution_id, execution_id)
        self.assertIsInstance(response.execution_id, UUID)

    def test_map_pipeline_result_with_none_execution_id(self):
        from app.services.ai.pipeline import PipelineResult

        result = PipelineResult(encounter_id=uuid4(), execution_id=None, status="success")
        response = map_pipeline_result(result)
        self.assertIsNone(response.execution_id)

    def test_map_pipeline_result_preserves_execution_id(self):
        from app.services.ai.pipeline import PipelineResult

        encounter_id = uuid4()
        execution_id = uuid4()
        result = PipelineResult(
            encounter_id=encounter_id,
            execution_id=execution_id,
            status="partial",
        )
        response = map_pipeline_result(result)
        self.assertEqual(response.execution_id, execution_id)
        self.assertEqual(response.encounter_id, encounter_id)
        self.assertEqual(response.status, "partial")


class AiPipelineAPITests(unittest.TestCase):
    """Tests for the POST /v1/encounters/{encounter_id}/ai-summary endpoint."""

    def setUp(self):
        self.engine = create_engine("sqlite:///:memory:")

        @event.listens_for(self.engine, "connect")
        def enable_foreign_keys(connection, _record):
            cursor = connection.cursor()
            cursor.execute("PRAGMA foreign_keys=ON")
            cursor.close()

        Base.metadata.create_all(self.engine)

        # Reset settings to defaults so tests don't pick up .env AI provider config
        _reset_env()

    def tearDown(self):
        Base.metadata.drop_all(self.engine)
        self.engine.dispose()

    def workspace(self, db: Session, name: str = "Hospital"):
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
                tenant_id=tenant.id, user_id=user.id, role="doctor", status="active"
            )
        )
        patient = Patient(
            tenant_id=tenant.id,
            owner_user_id=user.id,
            patient_code=f"PT-{uuid4().hex[:10].upper()}",
            name="Synthetic Patient",
            phone="+919876543210",
        )
        db.add(patient)
        db.commit()
        identity = AuthenticatedUser(
            user, AuthSession(user_id=user.id, token_hash="x" * 64), False
        )
        return tenant, user, patient, identity

    def _make_encounter(self, db, tenant, patient, identity, summary_status="draft"):
        encounter = Encounter(
            tenant_id=tenant.id,
            patient_id=patient.id,
            encounter_number="ENC-TEST-1",
            created_by_user_id=identity.user.id,
        )
        summary = DischargeSummary(
            tenant_id=tenant.id,
            patient_id=patient.id,
            encounter_id=encounter.id,
            template_type="standard",
            status=summary_status,
            created_by_user_id=identity.user.id,
            updated_by_user_id=identity.user.id,
        )
        encounter.summary = summary
        db.add(encounter)
        db.commit()
        db.refresh(encounter)
        return encounter

    def test_successful_pipeline_execution(self):
        """A successful pipeline run returns a PipelineResponse with draft status."""
        with Session(self.engine) as db:
            tenant, user, patient, identity = self.workspace(db)
            encounter = self._make_encounter(db, tenant, patient, identity)

            mock_orchestrator = MagicMock(spec=PipelineOrchestrator)
            mock_result = MagicMock()
            mock_result.encounter_id = encounter.id
            mock_result.execution_id = uuid4()
            mock_result.status = "success"
            mock_result.generation_result = None
            mock_result.validation_result = None
            mock_result.warnings = []
            mock_result.errors = []
            mock_result.stage_statuses = {}
            mock_orchestrator.process_encounter_with_job.return_value = mock_result

            response = generate_ai_summary(
                encounter_id=encounter.id,
                identity=identity,
                db=db,
                orchestrator=mock_orchestrator,
            )

            self.assertIsInstance(response, PipelineResponse)
            self.assertEqual(response.encounter_id, encounter.id)
            self.assertEqual(response.execution_id, mock_result.execution_id)
            self.assertEqual(response.status, "success")
            mock_orchestrator.process_encounter_with_job.assert_called_once_with(
                db=db,
                tenant_id=tenant.id,
                encounter_id=encounter.id,
            )

    def test_draft_status_is_always_draft(self):
        """The generated draft status is always 'draft', never approved."""
        with Session(self.engine) as db:
            tenant, user, patient, identity = self.workspace(db)
            encounter = self._make_encounter(db, tenant, patient, identity)

            from app.services.ai.contracts import (
                DraftSection,
                GenerationResult,
                StructuredDischargeDraft,
            )
            from app.services.ai.normalization_contracts import NormalizationResult
            from app.services.ai.validation_contracts import ValidationResult

            mock_orchestrator = MagicMock(spec=PipelineOrchestrator)
            mock_result = MagicMock()
            mock_result.encounter_id = encounter.id
            mock_result.execution_id = uuid4()
            mock_result.status = "partial"
            mock_result.generation_result = GenerationResult(
                provider="mock",
                model="mock-v1",
                draft=StructuredDischargeDraft(
                    status="draft",
                    sections={
                        "patient_and_encounter_details": DraftSection(
                            text="Patient DOB: 01/15/1980.",
                            source_references=["upload:abc"],
                            missing_information=["name"],
                            conflicts=[],
                        ),
                    },
                    global_warnings=[],
                    requires_clinician_review=True,
                ),
                input_artifact_ids=[uuid4()],
            )
            mock_result.validation_result = ValidationResult(
                encounter_id=encounter.id,
                status="warnings",
                issues=[],
                summary="Validation completed with warnings",
                can_proceed_to_review=True,
            )
            mock_result.warnings = ["Mock transcription warning"]
            mock_result.errors = []
            mock_result.stage_statuses = {
                "build_context": "success",
                "extract_documents": "success",
                "normalize": "success",
                "generate": "success",
                "validate": "success",
            }
            mock_orchestrator.process_encounter_with_job.return_value = mock_result

            response = generate_ai_summary(
                encounter_id=encounter.id,
                identity=identity,
                db=db,
                orchestrator=mock_orchestrator,
            )

            self.assertIsNotNone(response.draft)
            self.assertEqual(response.draft.status, "draft")
            self.assertTrue(response.draft.requires_clinician_review)

    def test_encounter_not_found_returns_404(self):
        """A non-existent encounter returns HTTP 404."""
        with Session(self.engine) as db:
            tenant, user, patient, identity = self.workspace(db)

            mock_orchestrator = MagicMock(spec=PipelineOrchestrator)

            from fastapi import HTTPException
            with self.assertRaises(HTTPException) as caught:
                generate_ai_summary(
                    encounter_id=uuid4(),
                    identity=identity,
                    db=db,
                    orchestrator=mock_orchestrator,
                )
            self.assertEqual(caught.exception.status_code, 404)
            self.assertIn("not found", str(caught.exception.detail).lower())

    def test_tenant_isolation_blocks_other_tenant(self):
        """A user from another tenant cannot process an encounter."""
        with Session(self.engine) as db:
            tenant, user, patient, identity = self.workspace(db)
            encounter = self._make_encounter(db, tenant, patient, identity)

            other_tenant, other_user, other_patient, other_identity = self.workspace(
                db, "Other Hospital"
            )

            mock_orchestrator = MagicMock(spec=PipelineOrchestrator)

            from fastapi import HTTPException
            with self.assertRaises(HTTPException) as caught:
                generate_ai_summary(
                    encounter_id=encounter.id,
                    identity=other_identity,
                    db=db,
                    orchestrator=mock_orchestrator,
                )
            self.assertEqual(caught.exception.status_code, 404)

    def test_approved_summary_cannot_be_regenerated(self):
        """An approved summary returns 409 and does not run the pipeline."""
        with Session(self.engine) as db:
            tenant, user, patient, identity = self.workspace(db)
            encounter = self._make_encounter(
                db, tenant, patient, identity, summary_status="approved"
            )

            mock_orchestrator = MagicMock(spec=PipelineOrchestrator)

            from fastapi import HTTPException
            with self.assertRaises(HTTPException) as caught:
                generate_ai_summary(
                    encounter_id=encounter.id,
                    identity=identity,
                    db=db,
                    orchestrator=mock_orchestrator,
                )
            self.assertEqual(caught.exception.status_code, 409)
            self.assertIn("approved", str(caught.exception.detail).lower())
            mock_orchestrator.process_encounter_with_job.assert_not_called()

    def test_audit_event_recorded_when_processing_initiated(self):
        """An audit event is recorded when AI summary processing is initiated."""
        with Session(self.engine) as db:
            tenant, user, patient, identity = self.workspace(db)
            encounter = self._make_encounter(db, tenant, patient, identity)

            mock_orchestrator = MagicMock(spec=PipelineOrchestrator)
            mock_result = MagicMock()
            mock_result.encounter_id = encounter.id
            mock_result.execution_id = uuid4()
            mock_result.status = "success"
            mock_result.generation_result = None
            mock_result.validation_result = None
            mock_result.warnings = []
            mock_result.errors = []
            mock_result.stage_statuses = {}
            mock_orchestrator.process_encounter_with_job.return_value = mock_result

            generate_ai_summary(
                encounter_id=encounter.id,
                identity=identity,
                db=db,
                orchestrator=mock_orchestrator,
            )

            # Verify the audit event was recorded
            events = (
                db.query(AuditEvent)
                .filter(
                    AuditEvent.tenant_id == tenant.id,
                    AuditEvent.action == "encounter.ai_summary.processing.initiated",
                )
                .all()
            )
            self.assertEqual(len(events), 1)
            event = events[0]
            self.assertEqual(event.resource_type, "encounter")
            self.assertEqual(event.resource_id, encounter.id)
            self.assertEqual(event.actor_user_id, identity.user.id)
            self.assertEqual(event.actor_type, "user")
            self.assertEqual(event.outcome, "success")
            self.assertEqual(event.reason_code, "processing_initiated")

    def test_pipeline_validation_findings_returned(self):
        """Validation issues are mapped to the response correctly."""
        with Session(self.engine) as db:
            tenant, user, patient, identity = self.workspace(db)
            encounter = self._make_encounter(db, tenant, patient, identity)

            from app.services.ai.contracts import GenerationResult, StructuredDischargeDraft
            from app.services.ai.normalization_contracts import NormalizationResult
            from app.services.ai.validation_contracts import (
                ValidationIssue,
                ValidationResult,
                ValidationSeverity,
            )

            mock_orchestrator = MagicMock(spec=PipelineOrchestrator)
            mock_result = MagicMock()
            mock_result.encounter_id = encounter.id
            mock_result.execution_id = uuid4()
            mock_result.status = "error"
            mock_result.generation_result = GenerationResult(
                provider="mock",
                model="mock-v1",
                draft=StructuredDischargeDraft(
                    status="draft",
                    sections={},
                    global_warnings=[],
                    requires_clinician_review=True,
                ),
                input_artifact_ids=[],
            )
            mock_result.validation_result = ValidationResult(
                encounter_id=encounter.id,
                status="critical",
                issues=[
                    ValidationIssue(
                        severity="critical",
                        field="patient_demographics.name",
                        description="Patient name is required",
                        source_references=["upload:abc#page:1"],
                        section="patient_and_encounter_details",
                    ),
                ],
                summary="Critical validation issues found",
                can_proceed_to_review=False,
            )
            mock_result.warnings = []
            mock_result.errors = ["Validation failed critically"]
            mock_result.stage_statuses = {
                "build_context": "success",
                "extract_documents": "success",
                "normalize": "success",
                "generate": "success",
                "validate": "success",
            }
            mock_orchestrator.process_encounter_with_job.return_value = mock_result

            response = generate_ai_summary(
                encounter_id=encounter.id,
                identity=identity,
                db=db,
                orchestrator=mock_orchestrator,
            )

            self.assertEqual(response.status, "error")
            self.assertEqual(len(response.validation_issues), 1)
            issue = response.validation_issues[0]
            self.assertEqual(issue.severity, "critical")
            self.assertEqual(issue.field, "patient_demographics.name")
            self.assertEqual(issue.source_references, ["upload:abc#page:1"])
            self.assertFalse(response.validation_can_proceed_to_review)

    def test_pipeline_warnings_returned(self):
        """Processing warnings are mapped to the response."""
        with Session(self.engine) as db:
            tenant, user, patient, identity = self.workspace(db)
            encounter = self._make_encounter(db, tenant, patient, identity)

            mock_orchestrator = MagicMock(spec=PipelineOrchestrator)
            mock_result = MagicMock()
            mock_result.encounter_id = encounter.id
            mock_result.execution_id = uuid4()
            mock_result.status = "partial"
            mock_result.generation_result = None
            mock_result.validation_result = None
            mock_result.warnings = [
                "Audio transcription failed for upload 1",
                "Document extraction unavailable: storage not configured",
            ]
            mock_result.errors = []
            mock_result.stage_statuses = {
                "build_context": "success",
                "extract_documents": "failed",
                "normalize": "skipped",
                "generate": "skipped",
                "validate": "skipped",
            }
            mock_orchestrator.process_encounter_with_job.return_value = mock_result

            response = generate_ai_summary(
                encounter_id=encounter.id,
                identity=identity,
                db=db,
                orchestrator=mock_orchestrator,
            )

            self.assertEqual(response.status, "partial")
            self.assertEqual(len(response.warnings), 2)
            self.assertIn("Audio transcription failed", response.warnings[0])

    def test_storage_failure_handled_gracefully(self):
        """StorageUnavailable is caught and reported as a warning, not a crash."""
        with Session(self.engine) as db:
            tenant, user, patient, identity = self.workspace(db)
            encounter = self._make_encounter(db, tenant, patient, identity)

            # Patch get_upload_storage to raise StorageUnavailable
            with patch(
                "app.services.ai.pipeline.get_upload_storage",
                side_effect=StorageUnavailable("not configured"),
            ):
                mock_orchestrator = MagicMock(spec=PipelineOrchestrator)
                mock_result = MagicMock()
                mock_result.encounter_id = encounter.id
                mock_result.execution_id = uuid4()
                mock_result.status = "partial"
                mock_result.generation_result = None
                mock_result.validation_result = None
                mock_result.warnings = [
                    "Document extraction unavailable: private storage is not configured."
                ]
                mock_result.errors = []
                mock_result.stage_statuses = {
                    "build_context": "success",
                    "extract_documents": "failed",
                    "normalize": "skipped",
                    "generate": "skipped",
                    "validate": "skipped",
                }
                mock_orchestrator.process_encounter_with_job.return_value = mock_result

                response = generate_ai_summary(
                    encounter_id=encounter.id,
                    identity=identity,
                    db=db,
                    orchestrator=mock_orchestrator,
                )

                self.assertEqual(response.status, "partial")
                self.assertTrue(
                    any("storage" in w.lower() for w in response.warnings)
                )

    def test_pipeline_exception_handled(self):
        """Unexpected pipeline exceptions return an error response."""
        with Session(self.engine) as db:
            tenant, user, patient, identity = self.workspace(db)
            encounter = self._make_encounter(db, tenant, patient, identity)

            mock_orchestrator = MagicMock(spec=PipelineOrchestrator)
            mock_orchestrator.process_encounter_with_job.side_effect = RuntimeError(
                "Unexpected pipeline failure"
            )

            from fastapi import HTTPException
            with self.assertRaises(HTTPException) as caught:
                generate_ai_summary(
                    encounter_id=encounter.id,
                    identity=identity,
                    db=db,
                    orchestrator=mock_orchestrator,
                )
            self.assertEqual(caught.exception.status_code, 500)
            self.assertIn("pipeline", str(caught.exception.detail).lower())


if __name__ == "__main__":
    unittest.main()
