"""Unit tests for the AI pipeline orchestrator.

Tests cover:
- Document-only encounter
- Audio-only encounter
- Mixed documents and audio
- Multiple documents where one extraction fails
- Transcription failure with usable documents
- Empty encounter / no usable clinical input
- Normalization failure
- Generation failure
- Validation errors and warnings
- Source-reference preservation
- No automatic approval
- Dependency injection with mock components

Tests use mocks exclusively - no database connection or real AI providers required.
"""

from __future__ import annotations

import unittest
from unittest.mock import MagicMock, patch
from uuid import UUID, uuid4

from app.services.ai.contracts import (
    DraftSection,
    EncounterContext,
    GenerationResult,
    SourceArtifact,
    StructuredDischargeDraft,
)
from app.services.ai.document_extractor import DocumentExtractorService
from app.services.ai.extraction_contracts import DocumentExtractionResult
from app.services.ai.generation_service import GenerationService
from app.services.ai.normalization_contracts import (
    Allergy,
    Diagnosis,
    EncounterDates,
    ExaminationFinding,
    FindingStatus,
    FollowUpInstruction,
    HistoryEntry,
    Investigation,
    Medication,
    NormalizationResult,
    NormalizedClinicalData,
    NormalizedValue,
    PatientDemographics,
    Procedure,
    SourceReference,
    Symptom,
)
from app.services.ai.normalization_service import MockNormalizationService as NormalizationService
from app.services.ai.pipeline import PipelineOrchestrator, PipelineResult
from app.services.ai.transcription_contracts import (
    ProviderTranscriptionResult,
    TranscriptionResult,
    TranscriptionSegment,
)
from app.services.ai.transcription_service import TranscriptionService
from app.services.ai.validation_service import ValidationService
from app.services.storage import StorageUnavailable
from app.services.ai.validation_contracts import (
    ValidationIssue,
    ValidationResult,
    ValidationSeverity,
)

ENCOUNTER_ID = uuid4()
TENANT_ID = uuid4()


def _make_artifact(
    upload_id: UUID,
    kind: str = "document",
    filename: str = "test.pdf",
    content_type: str = "application/pdf",
    status: str = "clean",
    storage_key: str | None = None,
) -> SourceArtifact:
    """Create a SourceArtifact for testing."""
    return SourceArtifact(
        upload_id=upload_id,
        kind=kind,  # type: ignore[arg-type]
        filename=filename,
        content_type=content_type,
        status=status,
        source_reference=f"upload:{upload_id}",
        storage_key=storage_key,
    )


def _make_extraction_result(
    upload_id: UUID,
    filename: str,
    content_type: str,
    status: str = "success",
    full_text: str = "",
    page_count: int = 1,
    warnings: list[str] | None = None,
    errors: list[str] | None = None,
) -> DocumentExtractionResult:
    """Create a DocumentExtractionResult for testing."""
    return DocumentExtractionResult(
        upload_id=upload_id,
        filename=filename,
        content_type=content_type,
        status=status,
        pages=[],
        full_text=full_text,
        page_count=page_count,
        warnings=warnings or [],
        errors=errors or [],
    )


def _make_transcription_result(
    upload_id: UUID,
    filename: str,
    content_type: str,
    status: str = "success",
    text: str = "Transcribed text",
    errors: list[str] | None = None,
    warnings: list[str] | None = None,
) -> TranscriptionResult:
    """Create a TranscriptionResult for testing."""
    return TranscriptionResult(
        upload_id=upload_id,
        filename=filename,
        content_type=content_type,
        status=status,
        text=text,
        language="en",
        segments=[],
        duration_seconds=10.0,
        confidence=95.0,
        provider="mock",
        model="mock-v1",
        warnings=warnings or [],
        errors=errors or [],
    )


def _make_normalization_result(
    encounter_id: UUID,
    status: str = "success",
    data: NormalizedClinicalData | None = None,
    symptoms: list[Symptom] | None = None,
    provider: str = "mock",
    warnings: list[str] | None = None,
    errors: list[str] | None = None,
) -> NormalizationResult:
    """Create a NormalizationResult for testing."""
    if data is None:
        data = NormalizedClinicalData(
            encounter_id=encounter_id,
            symptoms=symptoms or [],
        )
    return NormalizationResult(
        encounter_id=encounter_id,
        status=status,
        data=data,
        provider=provider,
        model="mock-v1",
        warnings=warnings or [],
        errors=errors or [],
    )


def _make_generation_result(
    encounter_id: UUID,
    draft: StructuredDischargeDraft | None = None,
    provider: str = "mock",
    input_artifact_ids: list[UUID] | None = None,
) -> GenerationResult:
    """Create a GenerationResult for testing."""
    if draft is None:
        draft = StructuredDischargeDraft(
            status="draft",
            sections={},
            global_warnings=[],
            requires_clinician_review=True,
        )
    return GenerationResult(
        provider=provider,
        model="mock-v1",
        draft=draft,
        input_artifact_ids=input_artifact_ids or [],
    )


def _make_validation_result(
    encounter_id: UUID,
    status: str = "valid",
    issues: list[ValidationIssue] | None = None,
    summary: str = "All good",
    can_proceed_to_review: bool = True,
) -> ValidationResult:
    """Create a ValidationResult for testing."""
    return ValidationResult(
        encounter_id=encounter_id,
        status=status,
        issues=issues or [],
        summary=summary,
        can_proceed_to_review=can_proceed_to_review,
    )


def _make_mock_extractor(
    upload_results: dict[UUID, DocumentExtractionResult] | None = None,
) -> DocumentExtractorService:
    """Create a mock DocumentExtractorService."""
    extractor = MagicMock(spec=DocumentExtractorService)

    def fake_extract(
        *,
        upload_id: UUID,
        filename: str,
        content_type: str,
        body: bytes,
    ) -> DocumentExtractionResult:
        if upload_results and upload_id in upload_results:
            return upload_results[upload_id]
        return DocumentExtractionResult(
            upload_id=upload_id,
            filename=filename,
            content_type=content_type,
            status="success",
            full_text="Extracted document text",
            page_count=1,
        )

    extractor.extract.side_effect = fake_extract
    return extractor


def _make_body_capturing_extractor() -> DocumentExtractorService:
    """Create an extractor mock that records the body passed to extract."""
    extractor = MagicMock(spec=DocumentExtractorService)
    captured: dict[UUID, bytes] = {}

    def fake_extract(
        *,
        upload_id: UUID,
        filename: str,
        content_type: str,
        body: bytes,
    ) -> DocumentExtractionResult:
        captured[upload_id] = body
        return DocumentExtractionResult(
            upload_id=upload_id,
            filename=filename,
            content_type=content_type,
            status="success",
            full_text="Extracted document text",
            page_count=1,
        )

    extractor.extract.side_effect = fake_extract
    extractor.captured_bodies = captured  # type: ignore[attr-defined]
    return extractor


def _make_mock_transcription_service(
    upload_results: dict[UUID, TranscriptionResult] | None = None,
) -> TranscriptionService:
    """Create a mock TranscriptionService."""
    service = MagicMock(spec=TranscriptionService)

    def fake_transcribe(
        *,
        upload_id: UUID,
        filename: str,
        content_type: str,
        body: bytes,
    ) -> TranscriptionResult:
        if upload_results and upload_id in upload_results:
            return upload_results[upload_id]
        return TranscriptionResult(
            upload_id=upload_id,
            filename=filename,
            content_type=content_type,
            status="success",
            text="Transcribed audio text",
            language="en",
            segments=[],
            duration_seconds=10.0,
            confidence=95.0,
            provider="mock",
            model="mock-v1",
        )

    service.transcribe.side_effect = fake_transcribe
    return service


def _make_mock_normalization_service(
    result: NormalizationResult | None = None,
    should_raise: bool = False,
) -> NormalizationService:
    """Create a mock NormalizationService."""
    service = MagicMock(spec=NormalizationService)

    def fake_normalize(context: EncounterContext) -> NormalizationResult:
        if should_raise:
            raise Exception("Normalization failed")
        return result or NormalizationResult(
            encounter_id=context.encounter_id,
            status="success",
            data=NormalizedClinicalData(encounter_id=context.encounter_id),
            provider="mock",
        )

    service.normalize.side_effect = fake_normalize
    return service


def _make_mock_generation_service(
    result: GenerationResult | None = None,
    should_raise: bool = False,
) -> GenerationService:
    """Create a mock GenerationService."""
    service = MagicMock(spec=GenerationService)

    def fake_generate(normalization_result: NormalizationResult) -> GenerationResult:
        if should_raise:
            raise Exception("Generation failed")
        return result or GenerationResult(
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

    service.generate.side_effect = fake_generate
    return service


def _make_mock_validation_service(
    result: ValidationResult | None = None,
    should_raise: bool = False,
) -> ValidationService:
    """Create a mock ValidationService."""
    service = MagicMock(spec=ValidationService)

    def fake_validate(
        normalization_result: NormalizationResult,
        generation_result: GenerationResult,
    ) -> ValidationResult:
        if should_raise:
            raise Exception("Validation failed")
        return result or ValidationResult(
            encounter_id=normalization_result.encounter_id,
            status="valid",
            issues=[],
            summary="All good",
            can_proceed_to_review=True,
        )

    service.validate.side_effect = fake_validate
    return service


class TestPipelineOrchestrator(unittest.TestCase):
    """Tests for the PipelineOrchestrator."""

    def setUp(self) -> None:
        self.encounter_id = ENCOUNTER_ID
        self.tenant_id = TENANT_ID
        self.upload_id_1 = uuid4()
        self.upload_id_2 = uuid4()

    def _make_context(
        self,
        transcripts: list[str] | None = None,
        artifacts: list[SourceArtifact] | None = None,
    ) -> EncounterContext:
        """Create an EncounterContext for testing."""
        if artifacts is None:
            artifacts = []
        if transcripts is None:
            transcripts = []
        return EncounterContext(
            tenant_id=self.tenant_id,
            encounter_id=self.encounter_id,
            patient_id=uuid4(),
            encounter_number="ENC-2026-TEST",
            template_type="standard",
            artifacts=artifacts,
            transcripts=transcripts,
        )

    def test_document_only_extraction(self):
        """Document-only encounter: extraction → normalization → generation → validation."""
        upload_id = uuid4()
        artifact = _make_artifact(upload_id, kind="document", filename="note.pdf")
        extraction_result = _make_extraction_result(
            upload_id=upload_id,
            filename="note.pdf",
            content_type="application/pdf",
            full_text="Patient DOB: 01/15/1980. Diagnosis: Pneumonia.",
        )

        extraction_service = _make_mock_extractor(
            {upload_id: extraction_result}
        )
        transcription_service = _make_mock_transcription_service()
        normalization_service = _make_mock_normalization_service(
            _make_normalization_result(
                self.encounter_id,
                data=NormalizedClinicalData(
                    encounter_id=self.encounter_id,
                    patient_demographics=PatientDemographics(
                        date_of_birth=NormalizedValue(
                            status="present",
                            values=["01/15/1980"],
                            selected_value="01/15/1980"),
                        ),
                    ),
                ),
            )
        
        generation_service = _make_mock_generation_service(
            _make_generation_result(
                self.encounter_id,
                draft=StructuredDischargeDraft(
                    status="draft",
                    sections={
                        "patient_and_encounter_details": DraftSection(
                            text="Patient Name: Not documented | Date of Birth: 01/15/1980 | Gender: Not documented | Medical Record Number: Not documented",
                            source_references=[f"upload:{upload_id}"],
                            missing_information=["patient name", "gender", "medical record number"],
                            conflicts=[],
                        ),
                    },
                    global_warnings=[],
                    requires_clinician_review=True,
                ),
                input_artifact_ids=[upload_id],
            )
        )
        validation_service = _make_mock_validation_service(
            _make_validation_result(
                self.encounter_id,
                status="valid",
            )
        )

        service = PipelineOrchestrator(
            transcription_service=transcription_service,
            document_extractor=extraction_service,
            normalization_service=normalization_service,
            generation_service=generation_service,
            validation_service=validation_service,
        )

        with patch(
            "app.services.ai.pipeline.build_encounter_context"
        ) as mock_build:
            mock_build.return_value = EncounterContext(
                tenant_id=self.tenant_id,
                encounter_id=self.encounter_id,
                patient_id=uuid4(),
                encounter_number="ENC-2026-TEST",
                template_type="standard",
                artifacts=[artifact],
                transcripts=[],
                warnings=[],
            )
            result = service.process_encounter(
                db=MagicMock(),
                tenant_id=self.tenant_id,
                encounter_id=self.encounter_id,
            )

        self.assertIsInstance(result, PipelineResult)
        self.assertEqual(result.status, "success")
        self.assertEqual(result.encounter_id, self.encounter_id)
        self.assertIsNotNone(result.normalization_result)
        self.assertIsNotNone(result.generation_result)
        self.assertIsNotNone(result.validation_result)
        self.assertEqual(result.validation_result.status, "valid")
        self.assertTrue(result.validation_result.can_proceed_to_review)
        self.assertEqual(result.stage_statuses["build_context"], "success")
        self.assertEqual(result.stage_statuses["extract_documents"], "success")
        self.assertEqual(result.stage_statuses["normalize"], "success")
        self.assertEqual(result.stage_statuses["generate"], "success")
        self.assertEqual(result.stage_statuses["validate"], "success")

    def test_audio_only_transcription(self):
        """Audio-only encounter: transcription → normalization → generation → validation."""
        upload_id = uuid4()
        artifact = _make_artifact(
            upload_id,
            kind="audio",
            filename="recording.wav",
            content_type="audio/wav",
        )
        transcription_result = _make_transcription_result(
            upload_id=upload_id,
            filename="recording.wav",
            content_type="audio/wav",
            text="Patient reports chest pain for 2 days.",
        )

        extraction_service = _make_mock_extractor()
        transcription_service = _make_mock_transcription_service(
            {upload_id: transcription_result}
        )
        normalization_service = _make_mock_normalization_service(
            _make_normalization_result(
                self.encounter_id,
                data=NormalizedClinicalData(
                    encounter_id=self.encounter_id,
                    symptoms=[
                        Symptom(
                            name=NormalizedValue(
                                status="present",
                                values=["Chest pain for 2 days"],
                                selected_value="Chest pain for 2 days",
                                source_references=[
                                    SourceReference(
                                        source_reference=f"upload:{upload_id}",
                                        raw_text="Patient reports chest pain for 2 days.",
                                    )
                                ],
                            ),
                        ),
                    ],
                ),
            )
        )
        generation_service = _make_mock_generation_service(
            _make_generation_result(
                self.encounter_id,
                draft=StructuredDischargeDraft(
                    status="draft",
                    sections={
                        "symptoms": DraftSection(
                            text="Symptom: Chest pain for 2 days",
                            source_references=[f"upload:{upload_id}"],
                            missing_information=[],
                            conflicts=[],
                        ),
                    },
                    global_warnings=[],
                    requires_clinician_review=True,
                ),
                input_artifact_ids=[upload_id],
            )
        )
        validation_service = _make_mock_validation_service(
            _make_validation_result(self.encounter_id, status="valid")
        )

        service = PipelineOrchestrator(
            transcription_service=transcription_service,
            document_extractor=extraction_service,
            normalization_service=normalization_service,
            generation_service=generation_service,
            validation_service=validation_service,
        )

        with patch(
            "app.services.ai.pipeline.build_encounter_context"
        ) as mock_build:
            mock_build.return_value = EncounterContext(
                tenant_id=self.tenant_id,
                encounter_id=self.encounter_id,
                patient_id=uuid4(),
                encounter_number="ENC-2026-TEST",
                template_type="standard",
                artifacts=[artifact],
                transcripts=["Patient reports chest pain for 2 days."],
                warnings=[],
            )
            result = service.process_encounter(
                db=MagicMock(),
                tenant_id=self.tenant_id,
                encounter_id=self.encounter_id,
            )

        self.assertEqual(result.status, "success")
        self.assertEqual(result.stage_statuses["extract_documents"], "success")
        self.assertEqual(result.stage_statuses["normalize"], "success")
        self.assertEqual(result.stage_statuses["generate"], "success")
        self.assertEqual(result.stage_statuses["validate"], "success")

    def test_mixed_audio_and_documents(self):
        """Mixed audio and document uploads: both contribute to normalization."""
        doc_upload_id = uuid4()
        audio_upload_id = uuid4()
        doc_artifact = _make_artifact(
            doc_upload_id, kind="document", filename="note.pdf"
        )
        audio_artifact = _make_artifact(
            audio_upload_id, kind="audio", filename="rec.wav", content_type="audio/wav"
        )

        extraction_service = _make_mock_extractor(
            {
                doc_upload_id: _make_extraction_result(
                    upload_id=doc_upload_id,
                    filename="note.pdf",
                    content_type="application/pdf",
                    full_text="Patient DOB: 01/15/1980.",
                )
            }
        )
        transcription_service = _make_mock_transcription_service(
            {
                audio_upload_id: _make_transcription_result(
                    upload_id=audio_upload_id,
                    filename="rec.wav",
                    content_type="audio/wav",
                    text="Symptom: Chest pain.",
                )
            }
        )
        normalization_service = _make_mock_normalization_service(
            _make_normalization_result(
                self.encounter_id,
                data=NormalizedClinicalData(
                    encounter_id=self.encounter_id,
                    patient_demographics=PatientDemographics(
                        date_of_birth=NormalizedValue(
                            status="present",
                            values=["01/15/1980"],
                            selected_value="01/15/1980"),
                        ),
                    ),
                    symptoms=[
                        Symptom(
                            name=NormalizedValue(
                                status="present",
                                values=["Chest pain"],
                                selected_value="Chest pain",
                            ),
                        ),
                    ],
                ),
            )
        
        generation_service = _make_mock_generation_service(
            _make_generation_result(
                self.encounter_id,
                draft=StructuredDischargeDraft(
                    status="draft",
                    sections={
                        "patient_and_encounter_details": DraftSection(
                            text="Date of Birth: 01/15/1980",
                            source_references=[f"upload:{doc_upload_id}"],
                            missing_information=["patient name"],
                            conflicts=[],
                        ),
                        "symptoms": DraftSection(
                            text="Symptom: Chest pain",
                            source_references=[f"upload:{audio_upload_id}"],
                            missing_information=[],
                            conflicts=[],
                        ),
                    },
                    global_warnings=[],
                    requires_clinician_review=True,
                ),
                input_artifact_ids=[doc_upload_id, audio_upload_id],
            )
        )
        validation_service = _make_mock_validation_service(
            _make_validation_result(self.encounter_id, status="valid")
        )

        service = PipelineOrchestrator(
            transcription_service=transcription_service,
            document_extractor=extraction_service,
            normalization_service=normalization_service,
            generation_service=generation_service,
            validation_service=validation_service,
        )

        with patch(
            "app.services.ai.pipeline.build_encounter_context"
        ) as mock_build:
            mock_build.return_value = EncounterContext(
                tenant_id=self.tenant_id,
                encounter_id=self.encounter_id,
                patient_id=uuid4(),
                encounter_number="ENC-2026-TEST",
                template_type="standard",
                artifacts=[doc_artifact, audio_artifact],
                transcripts=["Symptom: Chest pain."],
                warnings=[],
            )
            result = service.process_encounter(
                db=MagicMock(),
                tenant_id=self.tenant_id,
                encounter_id=self.encounter_id,
            )

        self.assertEqual(result.status, "success")
        self.assertEqual(len(result.normalization_result.data.symptoms), 1)

    def test_document_extraction_failure_does_not_crash(self):
        """Multiple documents: one extraction fails, others continue."""
        upload_id_1 = uuid4()
        upload_id_2 = uuid4()
        artifact_1 = _make_artifact(upload_id_1, kind="document", filename="doc1.pdf")
        artifact_2 = _make_artifact(upload_id_2, kind="document", filename="doc2.pdf")

        extraction_service = _make_mock_extractor(
            {
                upload_id_1: _make_extraction_result(
                    upload_id=upload_id_1,
                    filename="doc1.pdf",
                    content_type="application/pdf",
                    full_text="Patient DOB: 01/15/1980.",
                ),
                upload_id_2: _make_extraction_result(
                    upload_id=upload_id_2,
                    filename="doc2.pdf",
                    content_type="application/pdf",
                    status="corrupted",
                    errors=["PDF could not be parsed"],
                ),
            }
        )
        transcription_service = _make_mock_transcription_service()
        normalization_service = _make_mock_normalization_service(
            _make_normalization_result(
                self.encounter_id,
                data=NormalizedClinicalData(
                    encounter_id=self.encounter_id,
                    patient_demographics=PatientDemographics(
                        date_of_birth=NormalizedValue(
                            status="present",
                            values=["01/15/1980"],
                            selected_value="01/15/1980"),
                        ),
                    ),
                ),
            )
        
        generation_service = _make_mock_generation_service()
        validation_service = _make_mock_validation_service(
            _make_validation_result(self.encounter_id, status="valid")
        )

        service = PipelineOrchestrator(
            transcription_service=transcription_service,
            document_extractor=extraction_service,
            normalization_service=normalization_service,
            generation_service=generation_service,
            validation_service=validation_service,
        )

        with patch(
            "app.services.ai.pipeline.build_encounter_context"
        ) as mock_build:
            mock_build.return_value = EncounterContext(
                tenant_id=self.tenant_id,
                encounter_id=self.encounter_id,
                patient_id=uuid4(),
                encounter_number="ENC-2026-TEST",
                template_type="standard",
                artifacts=[artifact_1, artifact_2],
                transcripts=[],
                warnings=[],
            )
            result = service.process_encounter(
                db=MagicMock(),
                tenant_id=self.tenant_id,
                encounter_id=self.encounter_id,
            )

        self.assertEqual(result.status, "success")
        self.assertEqual(len(result.normalization_result.data.patient_demographics.date_of_birth.values), 1)
        self.assertIn("corrupted", result.warnings[0].lower() if result.warnings else "")

    def test_transcription_failure_with_usable_documents(self):
        """Transcription fails but document extraction succeeds."""
        upload_id = uuid4()
        artifact = _make_artifact(
            upload_id, kind="document", filename="note.pdf"
        )

        extraction_service = _make_mock_extractor(
            {
                upload_id: _make_extraction_result(
                    upload_id=upload_id,
                    filename="note.pdf",
                    content_type="application/pdf",
                    full_text="Patient DOB: 01/15/1980.",
                )
            }
        )
        # Transcription service raises an exception
        transcription_service = MagicMock(spec=TranscriptionService)
        transcription_service.transcribe.side_effect = Exception("Transcription failed")
        normalization_service = _make_mock_normalization_service(
            _make_normalization_result(
                self.encounter_id,
                data=NormalizedClinicalData(
                    encounter_id=self.encounter_id,
                    patient_demographics=PatientDemographics(
                        date_of_birth=NormalizedValue(
                            status="present",
                            values=["01/15/1980"],
                            selected_value="01/15/1980"),
                        ),
                    ),
                ),
            )
        
        generation_service = _make_mock_generation_service()
        validation_service = _make_mock_validation_service(
            _make_validation_result(self.encounter_id, status="valid")
        )

        service = PipelineOrchestrator(
            transcription_service=transcription_service,
            document_extractor=extraction_service,
            normalization_service=normalization_service,
            generation_service=generation_service,
            validation_service=validation_service,
        )

        with patch(
            "app.services.ai.pipeline.build_encounter_context"
        ) as mock_build:
            mock_build.return_value = EncounterContext(
                tenant_id=self.tenant_id,
                encounter_id=self.encounter_id,
                patient_id=uuid4(),
                encounter_number="ENC-2026-TEST",
                template_type="standard",
                artifacts=[artifact],
                transcripts=[],
                warnings=["Audio transcription failed"],
            )
            result = service.process_encounter(
                db=MagicMock(),
                tenant_id=self.tenant_id,
                encounter_id=self.encounter_id,
            )

        self.assertEqual(result.status, "success")
        self.assertEqual(result.normalization_result.data.patient_demographics.date_of_birth.selected_value, "01/15/1980")

    def test_empty_encounter_no_usable_data(self):
        """Empty encounter with no clean uploads returns empty status."""
        service = PipelineOrchestrator(
            transcription_service=_make_mock_transcription_service(),
            document_extractor=_make_mock_extractor(),
            normalization_service=_make_mock_normalization_service(),
            generation_service=_make_mock_generation_service(),
            validation_service=_make_mock_validation_service(),
        )

        with patch(
            "app.services.ai.pipeline.build_encounter_context"
        ) as mock_build:
            mock_build.return_value = EncounterContext(
                tenant_id=self.tenant_id,
                encounter_id=self.encounter_id,
                patient_id=uuid4(),
                encounter_number="ENC-2026-TEST",
                template_type="standard",
                artifacts=[],
                transcripts=[],
                warnings=["No clean, supported encounter artifacts are available."],
            )
            result = service.process_encounter(
                db=MagicMock(),
                tenant_id=self.tenant_id,
                encounter_id=self.encounter_id,
            )

        self.assertEqual(result.status, "empty")
        self.assertEqual(result.stage_statuses["normalize"], "skipped")
        self.assertEqual(result.stage_statuses["generate"], "skipped")
        self.assertEqual(result.stage_statuses["validate"], "skipped")

    def test_normalization_failure(self):
        """Normalization failure stops pipeline without generating."""
        service = PipelineOrchestrator(
            transcription_service=_make_mock_transcription_service(),
            document_extractor=_make_mock_extractor(),
            normalization_service=_make_mock_normalization_service(
                should_raise=True
            ),
            generation_service=_make_mock_generation_service(),
            validation_service=_make_mock_validation_service(),
        )

        with patch(
            "app.services.ai.pipeline.build_encounter_context"
        ) as mock_build:
            mock_build.return_value = EncounterContext(
                tenant_id=self.tenant_id,
                encounter_id=self.encounter_id,
                patient_id=uuid4(),
                encounter_number="ENC-2026-TEST",
                template_type="standard",
                artifacts=[_make_artifact(uuid4(), kind="document")],
                transcripts=[],
                warnings=[],
            )
            result = service.process_encounter(
                db=MagicMock(),
                tenant_id=self.tenant_id,
                encounter_id=self.encounter_id,
            )

        self.assertEqual(result.status, "error")
        self.assertIsNone(result.generation_result)
        self.assertIsNone(result.validation_result)

    def test_generation_failure(self):
        """Generation failure stops pipeline without validation."""
        service = PipelineOrchestrator(
            transcription_service=_make_mock_transcription_service(),
            document_extractor=_make_mock_extractor(),
            normalization_service=_make_mock_normalization_service(),
            generation_service=_make_mock_generation_service(
                should_raise=True
            ),
            validation_service=_make_mock_validation_service(),
        )

        with patch(
            "app.services.ai.pipeline.build_encounter_context"
        ) as mock_build:
            mock_build.return_value = EncounterContext(
                tenant_id=self.tenant_id,
                encounter_id=self.encounter_id,
                patient_id=uuid4(),
                encounter_number="ENC-2026-TEST",
                template_type="standard",
                artifacts=[_make_artifact(uuid4(), kind="document")],
                transcripts=[],
                warnings=[],
            )
            result = service.process_encounter(
                db=MagicMock(),
                tenant_id=self.tenant_id,
                encounter_id=self.encounter_id,
            )

        self.assertEqual(result.status, "error")
        self.assertIsNone(result.validation_result)

    def test_validation_errors_block_review(self):
        """Validation errors prevent proceeding to review."""
        normalization_result = _make_normalization_result(
            self.encounter_id,
            status="partial",
        )
        generation_result = _make_generation_result(self.encounter_id)
        validation_result = _make_validation_result(
            self.encounter_id,
            status="errors",
            can_proceed_to_review=False,
        )

        service = PipelineOrchestrator(
            transcription_service=_make_mock_transcription_service(),
            document_extractor=_make_mock_extractor(),
            normalization_service=_make_mock_normalization_service(
                normalization_result
            ),
            generation_service=_make_mock_generation_service(
                generation_result
            ),
            validation_service=_make_mock_validation_service(
                validation_result
            ),
        )

        with patch(
            "app.services.ai.pipeline.build_encounter_context"
        ) as mock_build:
            mock_build.return_value = EncounterContext(
                tenant_id=self.tenant_id,
                encounter_id=self.encounter_id,
                patient_id=uuid4(),
                encounter_number="ENC-2026-TEST",
                template_type="standard",
                artifacts=[_make_artifact(uuid4(), kind="document")],
                transcripts=[],
                warnings=[],
            )
            result = service.process_encounter(
                db=MagicMock(),
                tenant_id=self.tenant_id,
                encounter_id=self.encounter_id,
            )

        self.assertEqual(result.status, "error")
        self.assertFalse(result.validation_result.can_proceed_to_review)

    def test_source_reference_preservation(self):
        """Source references are preserved through the pipeline."""
        upload_id = uuid4()
        artifact = _make_artifact(upload_id, kind="document", filename="note.pdf")
        extraction_result = _make_extraction_result(
            upload_id=upload_id,
            filename="note.pdf",
            content_type="application/pdf",
            full_text="Patient DOB: 01/15/1980.",
        )

        extraction_service = _make_mock_extractor(
            {upload_id: extraction_result}
        )
        transcription_service = _make_mock_transcription_service()
        normalization_service = _make_mock_normalization_service(
            _make_normalization_result(
                self.encounter_id,
                data=NormalizedClinicalData(
                    encounter_id=self.encounter_id,
                    patient_demographics=PatientDemographics(
                        date_of_birth=NormalizedValue(
                            status="present",
                            values=["01/15/1980"],
                            selected_value="01/15/1980"),
                            source_references=[
                                SourceReference(
                                    source_reference=f"upload:{upload_id}",
                                    raw_text="Patient DOB: 01/15/1980.",
                                )
                            ],
                        ),
                    ),
                ),
            )
        
        generation_service = _make_mock_generation_service(
            _make_generation_result(
                self.encounter_id,
                draft=StructuredDischargeDraft(
                    status="draft",
                    sections={
                        "patient_and_encounter_details": DraftSection(
                            text="Date of Birth: 01/15/1980",
                            source_references=[f"upload:{upload_id}"],
                            missing_information=[],
                            conflicts=[],
                        ),
                    },
                    global_warnings=[],
                    requires_clinician_review=True,
                ),
                input_artifact_ids=[upload_id],
            )
        )
        validation_service = _make_mock_validation_service(
            _make_validation_result(self.encounter_id, status="valid")
        )

        service = PipelineOrchestrator(
            transcription_service=transcription_service,
            document_extractor=extraction_service,
            normalization_service=normalization_service,
            generation_service=generation_service,
            validation_service=validation_service,
        )

        with patch(
            "app.services.ai.pipeline.build_encounter_context"
        ) as mock_build:
            mock_build.return_value = EncounterContext(
                tenant_id=self.tenant_id,
                encounter_id=self.encounter_id,
                patient_id=uuid4(),
                encounter_number="ENC-2026-TEST",
                template_type="standard",
                artifacts=[artifact],
                transcripts=[],
                warnings=[],
            )
            result = service.process_encounter(
                db=MagicMock(),
                tenant_id=self.tenant_id,
                encounter_id=self.encounter_id,
            )

        self.assertEqual(result.status, "success")
        self.assertEqual(len(result.generation_result.input_artifact_ids), 1)
        self.assertEqual(result.generation_result.input_artifact_ids[0], upload_id)

    def test_draft_remains_draft_not_approved(self):
        """Generated draft always has status 'draft' and requires clinician review."""
        service = PipelineOrchestrator(
            transcription_service=_make_mock_transcription_service(),
            document_extractor=_make_mock_extractor(),
            normalization_service=_make_mock_normalization_service(
                _make_normalization_result(
                    self.encounter_id,
                    data=NormalizedClinicalData(encounter_id=self.encounter_id),
                ),
            ),
            generation_service=_make_mock_generation_service(),
            validation_service=_make_mock_validation_service(
                _make_validation_result(self.encounter_id, status="valid")
            ),
        )

        with patch(
            "app.services.ai.pipeline.build_encounter_context"
        ) as mock_build:
            mock_build.return_value = EncounterContext(
                tenant_id=self.tenant_id,
                encounter_id=self.encounter_id,
                patient_id=uuid4(),
                encounter_number="ENC-2026-TEST",
                template_type="standard",
                artifacts=[_make_artifact(uuid4(), kind="document")],
                transcripts=[],
                warnings=[],
            )
            result = service.process_encounter(
                db=MagicMock(),
                tenant_id=self.tenant_id,
                encounter_id=self.encounter_id,
            )

        self.assertEqual(result.status, "success")
        self.assertEqual(result.generation_result.draft.status, "draft")
        self.assertTrue(result.generation_result.draft.requires_clinician_review)

    def test_dependency_injection_with_mock_components(self):
        """All components are injected and can be replaced in tests."""
        service = PipelineOrchestrator(
            transcription_service=_make_mock_transcription_service(),
            document_extractor=_make_mock_extractor(),
            normalization_service=_make_mock_normalization_service(),
            generation_service=_make_mock_generation_service(),
            validation_service=_make_mock_validation_service(),
        )

        # Verify all components are stored
        self.assertIsInstance(service.transcription_service, TranscriptionService)
        self.assertIsInstance(service.document_extractor, DocumentExtractorService)
        self.assertIsInstance(service.normalization_service, NormalizationService)
        self.assertIsInstance(service.generation_service, GenerationService)
        self.assertIsInstance(service.validation_service, ValidationService)

    def test_pdf_bytes_reach_extractor(self):
        """PDF actual bytes reach the document extractor."""
        upload_id = uuid4()
        pdf_bytes = b"%PDF-1.4 fake pdf content"
        artifact = _make_artifact(
            upload_id,
            kind="document",
            filename="note.pdf",
            content_type="application/pdf",
            storage_key=f"authenticated/{TENANT_ID}/{upload_id}",
        )

        extractor = _make_body_capturing_extractor()
        service = PipelineOrchestrator(
            transcription_service=_make_mock_transcription_service(),
            document_extractor=extractor,
            normalization_service=_make_mock_normalization_service(),
            generation_service=_make_mock_generation_service(),
            validation_service=_make_mock_validation_service(),
        )

        with patch(
            "app.services.ai.pipeline.build_encounter_context"
        ) as mock_build:
            mock_build.return_value = EncounterContext(
                tenant_id=self.tenant_id,
                encounter_id=self.encounter_id,
                patient_id=uuid4(),
                encounter_number="ENC-2026-TEST",
                template_type="standard",
                artifacts=[artifact],
                transcripts=[],
                warnings=[],
            )
            with patch(
                "app.services.ai.pipeline.CloudinaryUploadStorage"
            ) as mock_storage_cls:
                mock_storage = MagicMock()
                mock_storage.read_private_object.return_value = pdf_bytes
                mock_storage_cls.return_value = mock_storage
                result = service.process_encounter(
                    db=MagicMock(),
                    tenant_id=self.tenant_id,
                    encounter_id=self.encounter_id,
                )

        self.assertEqual(result.status, "success")
        self.assertIn(upload_id, extractor.captured_bodies)  # type: ignore[attr-defined]
        self.assertEqual(extractor.captured_bodies[upload_id], pdf_bytes)  # type: ignore[attr-defined]

    def test_docx_bytes_reach_extractor(self):
        """DOCX actual bytes reach the document extractor."""
        upload_id = uuid4()
        docx_bytes = b"PK fake docx zip content"
        artifact = _make_artifact(
            upload_id,
            kind="document",
            filename="note.docx",
            content_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
            storage_key=f"authenticated/{TENANT_ID}/{upload_id}",
        )

        extractor = _make_body_capturing_extractor()
        service = PipelineOrchestrator(
            transcription_service=_make_mock_transcription_service(),
            document_extractor=extractor,
            normalization_service=_make_mock_normalization_service(),
            generation_service=_make_mock_generation_service(),
            validation_service=_make_mock_validation_service(),
        )

        with patch(
            "app.services.ai.pipeline.build_encounter_context"
        ) as mock_build:
            mock_build.return_value = EncounterContext(
                tenant_id=self.tenant_id,
                encounter_id=self.encounter_id,
                patient_id=uuid4(),
                encounter_number="ENC-2026-TEST",
                template_type="standard",
                artifacts=[artifact],
                transcripts=[],
                warnings=[],
            )
            with patch(
                "app.services.ai.pipeline.CloudinaryUploadStorage"
            ) as mock_storage_cls:
                mock_storage = MagicMock()
                mock_storage.read_private_object.return_value = docx_bytes
                mock_storage_cls.return_value = mock_storage
                result = service.process_encounter(
                    db=MagicMock(),
                    tenant_id=self.tenant_id,
                    encounter_id=self.encounter_id,
                )

        self.assertEqual(result.status, "success")
        self.assertIn(upload_id, extractor.captured_bodies)  # type: ignore[attr-defined]
        self.assertEqual(extractor.captured_bodies[upload_id], docx_bytes)  # type: ignore[attr-defined]

    def test_empty_storage_bytes_handled_safely(self):
        """Empty storage content returns empty body to extractor without crashing."""
        upload_id = uuid4()
        artifact = _make_artifact(
            upload_id,
            kind="document",
            filename="empty.pdf",
            content_type="application/pdf",
            storage_key=f"authenticated/{TENANT_ID}/{upload_id}",
        )

        extractor = _make_body_capturing_extractor()
        service = PipelineOrchestrator(
            transcription_service=_make_mock_transcription_service(),
            document_extractor=extractor,
            normalization_service=_make_mock_normalization_service(),
            generation_service=_make_mock_generation_service(),
            validation_service=_make_mock_validation_service(),
        )

        with patch(
            "app.services.ai.pipeline.build_encounter_context"
        ) as mock_build:
            mock_build.return_value = EncounterContext(
                tenant_id=self.tenant_id,
                encounter_id=self.encounter_id,
                patient_id=uuid4(),
                encounter_number="ENC-2026-TEST",
                template_type="standard",
                artifacts=[artifact],
                transcripts=[],
                warnings=[],
            )
            with patch(
                "app.services.ai.pipeline.CloudinaryUploadStorage"
            ) as mock_storage_cls:
                mock_storage = MagicMock()
                mock_storage.read_private_object.return_value = b""
                mock_storage_cls.return_value = mock_storage
                result = service.process_encounter(
                    db=MagicMock(),
                    tenant_id=self.tenant_id,
                    encounter_id=self.encounter_id,
                )

        self.assertEqual(result.status, "success")
        self.assertIn(upload_id, extractor.captured_bodies)  # type: ignore[attr-defined]
        self.assertEqual(extractor.captured_bodies[upload_id], b"")  # type: ignore[attr-defined]

    def test_storage_unavailable_handled_safely(self):
        """StorageUnavailable is reported as a warning and does not crash the pipeline."""
        upload_id = uuid4()
        artifact = _make_artifact(
            upload_id,
            kind="document",
            filename="note.pdf",
            content_type="application/pdf",
            storage_key=f"authenticated/{TENANT_ID}/{upload_id}",
        )

        extractor = _make_body_capturing_extractor()
        service = PipelineOrchestrator(
            transcription_service=_make_mock_transcription_service(),
            document_extractor=extractor,
            normalization_service=_make_mock_normalization_service(),
            generation_service=_make_mock_generation_service(),
            validation_service=_make_mock_validation_service(),
        )

        with patch(
            "app.services.ai.pipeline.build_encounter_context"
        ) as mock_build:
            mock_build.return_value = EncounterContext(
                tenant_id=self.tenant_id,
                encounter_id=self.encounter_id,
                patient_id=uuid4(),
                encounter_number="ENC-2026-TEST",
                template_type="standard",
                artifacts=[artifact],
                transcripts=[],
                warnings=[],
            )
            with patch(
                "app.services.ai.pipeline.CloudinaryUploadStorage"
            ) as mock_storage_cls:
                mock_storage_cls.side_effect = StorageUnavailable("not configured")
                result = service.process_encounter(
                    db=MagicMock(),
                    tenant_id=self.tenant_id,
                    encounter_id=self.encounter_id,
                )

        self.assertEqual(result.status, "success")
        self.assertNotIn(upload_id, extractor.captured_bodies)  # type: ignore[attr-defined]
        self.assertTrue(any("storage" in w.lower() for w in result.warnings))

    def test_one_document_failure_does_not_block_another(self):
        """One document extraction failure does not prevent another document from being extracted."""
        upload_id_1 = uuid4()
        upload_id_2 = uuid4()
        bytes_1 = b"%PDF-1.4 document one"
        bytes_2 = b"%PDF-1.4 document two"

        artifact_1 = _make_artifact(
            upload_id_1, kind="document", filename="doc1.pdf",
            content_type="application/pdf",
            storage_key=f"authenticated/{TENANT_ID}/{upload_id_1}",
        )
        artifact_2 = _make_artifact(
            upload_id_2, kind="document", filename="doc2.pdf",
            content_type="application/pdf",
            storage_key=f"authenticated/{TENANT_ID}/{upload_id_2}",
        )

        extractor = _make_body_capturing_extractor()
        service = PipelineOrchestrator(
            transcription_service=_make_mock_transcription_service(),
            document_extractor=extractor,
            normalization_service=_make_mock_normalization_service(),
            generation_service=_make_mock_generation_service(),
            validation_service=_make_mock_validation_service(),
        )

        def read_side_effect(asset_id: str, content_type: str) -> bytes:
            if str(upload_id_1) in asset_id:
                raise StorageUnavailable("read failed for doc 1")
            return bytes_2 if str(upload_id_2) in asset_id else b""

        with patch(
            "app.services.ai.pipeline.build_encounter_context"
        ) as mock_build:
            mock_build.return_value = EncounterContext(
                tenant_id=self.tenant_id,
                encounter_id=self.encounter_id,
                patient_id=uuid4(),
                encounter_number="ENC-2026-TEST",
                template_type="standard",
                artifacts=[artifact_1, artifact_2],
                transcripts=[],
                warnings=[],
            )
            with patch(
                "app.services.ai.pipeline.CloudinaryUploadStorage"
            ) as mock_storage_cls:
                mock_storage = MagicMock()
                mock_storage.read_private_object.side_effect = read_side_effect
                mock_storage_cls.return_value = mock_storage
                result = service.process_encounter(
                    db=MagicMock(),
                    tenant_id=self.tenant_id,
                    encounter_id=self.encounter_id,
                )

        self.assertEqual(result.status, "success")
        self.assertNotIn(upload_id_1, extractor.captured_bodies)  # type: ignore[attr-defined]
        self.assertIn(upload_id_2, extractor.captured_bodies)  # type: ignore[attr-defined]
        self.assertEqual(extractor.captured_bodies[upload_id_2], bytes_2)  # type: ignore[attr-defined]
        self.assertTrue(any("storage" in w.lower() for w in result.warnings))

    def test_storage_failure_reported_as_warning(self):
        """Storage read failures are reported as warnings, not errors."""
        upload_id = uuid4()
        artifact = _make_artifact(
            upload_id,
            kind="document",
            filename="note.pdf",
            content_type="application/pdf",
            storage_key=f"authenticated/{TENANT_ID}/{upload_id}",
        )

        extractor = _make_body_capturing_extractor()
        service = PipelineOrchestrator(
            transcription_service=_make_mock_transcription_service(),
            document_extractor=extractor,
            normalization_service=_make_mock_normalization_service(),
            generation_service=_make_mock_generation_service(),
            validation_service=_make_mock_validation_service(),
        )

        with patch(
            "app.services.ai.pipeline.build_encounter_context"
        ) as mock_build:
            mock_build.return_value = EncounterContext(
                tenant_id=self.tenant_id,
                encounter_id=self.encounter_id,
                patient_id=uuid4(),
                encounter_number="ENC-2026-TEST",
                template_type="standard",
                artifacts=[artifact],
                transcripts=[],
                warnings=[],
            )
            with patch(
                "app.services.ai.pipeline.CloudinaryUploadStorage"
            ) as mock_storage_cls:
                mock_storage = MagicMock()
                mock_storage.read_private_object.side_effect = StorageUnavailable("read failed")
                mock_storage_cls.return_value = mock_storage
                result = service.process_encounter(
                    db=MagicMock(),
                    tenant_id=self.tenant_id,
                    encounter_id=self.encounter_id,
                )

        self.assertEqual(result.status, "success")
        self.assertEqual(result.errors, [])
        self.assertTrue(any("storage" in w.lower() for w in result.warnings))


if __name__ == "__main__":
    unittest.main()
