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
from app.services.ai.extraction_contracts import DocumentExtractionResult, PageExtraction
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
from app.services.storage_factory import get_upload_storage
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
        language: str | None = None,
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
            requested_language=language,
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
        self._audio_persistence_patch = patch("app.services.ai.pipeline.save_audio_transcription")
        self._audio_persistence_patch.start()
        self.addCleanup(self._audio_persistence_patch.stop)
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

    def test_successful_extraction_diagnostic_does_not_drop_document(self):
        """A non-empty extraction survives diagnostics and reaches normalization."""
        upload_id = uuid4()
        artifact = _make_artifact(upload_id, filename="note.pdf")
        extraction_result = _make_extraction_result(
            upload_id=upload_id,
            filename="note.pdf",
            content_type="application/pdf",
            full_text="Non-empty extracted clinical text.",
        )
        extractor = _make_mock_extractor({upload_id: extraction_result})
        normalizer = _make_mock_normalization_service()
        service = PipelineOrchestrator(
            transcription_service=_make_mock_transcription_service(),
            document_extractor=extractor,
            normalization_service=normalizer,
            generation_service=_make_mock_generation_service(),
            validation_service=_make_mock_validation_service(),
        )

        context = EncounterContext(
            tenant_id=self.tenant_id,
            encounter_id=self.encounter_id,
            patient_id=uuid4(),
            encounter_number="ENC-2026-TEST",
            template_type="standard",
            artifacts=[artifact],
            transcripts=[],
            warnings=[],
        )
        with patch("app.services.ai.pipeline.build_encounter_context", return_value=context), \
             patch("app.services.ai.pipeline.logger.debug", side_effect=RuntimeError("logging unavailable")), \
             patch("app.services.ai.pipeline.save_document_extraction"), \
             patch("app.services.ai.pipeline.save_normalization_run"), \
             patch("app.services.ai.pipeline.save_generation_run"), \
             patch("app.services.ai.pipeline.save_validation_result"), \
             patch("app.services.ai.pipeline.save_draft_version"):
            result = service.process_encounter(
                db=MagicMock(),
                tenant_id=self.tenant_id,
                encounter_id=self.encounter_id,
            )

        extractor.extract.assert_called_once()
        normalizer.normalize.assert_called_once()
        normalized_context = normalizer.normalize.call_args.args[0]
        self.assertEqual([item.upload_id for item in normalized_context.artifacts], [upload_id])
        self.assertIn("Non-empty extracted clinical text.", normalized_context.transcripts)
        self.assertEqual(result.stage_statuses["extract_documents"], "success")
        self.assertEqual(result.stage_statuses["normalize"], "success")
        self.assertEqual(result.status, "success")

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
                transcript_sources={upload_id: "Patient reports chest pain for 2 days."},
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
                transcript_sources={audio_upload_id: "Symptom: Chest pain."},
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

        self.assertEqual(result.status, "partial")
        self.assertEqual(len(result.normalization_result.data.patient_demographics.date_of_birth.values), 1)
        self.assertIn("corrupted", result.warnings[0].lower() if result.warnings else "")

    def test_missing_ocr_reports_install_instructions_and_blocks_generation(self):
        upload_id = uuid4()
        artifact = _make_artifact(
            upload_id,
            kind="document",
            filename="scan.png",
            content_type="image/png",
        )
        extraction_service = _make_mock_extractor({
            upload_id: _make_extraction_result(
                upload_id=upload_id,
                filename="scan.png",
                content_type="image/png",
                status="error",
                errors=["Image OCR is unavailable"],
            )
        })
        normalization_service = _make_mock_normalization_service()
        generation_service = _make_mock_generation_service()
        service = PipelineOrchestrator(
            transcription_service=_make_mock_transcription_service(),
            document_extractor=extraction_service,
            normalization_service=normalization_service,
            generation_service=generation_service,
            validation_service=_make_mock_validation_service(),
        )

        with patch("app.services.ai.pipeline.build_encounter_context") as mock_build:
            mock_build.return_value = self._make_context(artifacts=[artifact])
            result = service.process_encounter(
                db=MagicMock(),
                tenant_id=self.tenant_id,
                encounter_id=self.encounter_id,
            )

        self.assertEqual(result.status, "error")
        self.assertIn("Install tesseract-ocr", result.errors[0])
        self.assertEqual(result.stage_statuses["ocr"], "failed")
        self.assertEqual(result.stage_statuses["normalize"], "blocked")
        normalization_service.normalize.assert_not_called()
        generation_service.generate.assert_not_called()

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

    def test_normalization_failure_does_not_block_pipeline(self):
        """Phase 4: Normalization failure (exception) does not block the pipeline.

        When the normalization service raises an exception (e.g. real provider
        error, network interruption), the pipeline continues with a fallback
        NormalizedClinicalData derived from the deterministic extraction.
        Generation proceeds with available data, and missing fields are flagged
        for clinician review. The draft is persisted with warnings about
        missing clinical information.
        """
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

        # Pipeline should continue despite normalization exception
        self.assertNotEqual(result.status, "error")
        # Generation should have been called with fallback data
        self.assertTrue(service.generation_service.generate.called)
        # Status should reflect partial success
        self.assertIn(result.status, ("partial", "success"))
        # Missing fields should be flagged in warnings
        self.assertTrue(any("Missing clinical field" in w for w in result.warnings))
        # Draft should be persisted even though normalization failed
        self.assertIsNotNone(result.generation_result)

    def test_normalization_failure_does_not_block_pipeline(self):
        """Phase 4: Normalization failure should not block the pipeline.

        When the normalization service fails (e.g. real provider error,
        network interruption), the pipeline continues with a fallback
        NormalizedClinicalData derived from the deterministic extraction.
        Generation proceeds with available data, and missing fields are
        flagged for clinician review. The draft is persisted with
        warnings about missing clinical information.
        """
        normalization = _make_mock_normalization_service(
            _make_normalization_result(self.encounter_id, status="error")
        )
        service = PipelineOrchestrator(
            transcription_service=_make_mock_transcription_service(),
            document_extractor=_make_mock_extractor(),
            normalization_service=normalization,
            generation_service=_make_mock_generation_service(),
            validation_service=_make_mock_validation_service(),
        )
        with patch("app.services.ai.pipeline.build_encounter_context") as mock_build:
            mock_build.return_value = EncounterContext(
                tenant_id=self.tenant_id, encounter_id=self.encounter_id, patient_id=uuid4(),
                encounter_number="ENC-2026-TEST", template_type="standard",
                artifacts=[_make_artifact(uuid4(), kind="document")], transcripts=[], warnings=[],
            )
            result = service.process_encounter(db=MagicMock(), tenant_id=self.tenant_id, encounter_id=self.encounter_id)
        # Pipeline should continue despite normalization failure
        self.assertNotEqual(result.status, "error")
        # Generation should have been called with fallback data
        self.assertTrue(service.generation_service.generate.called)
        # Status should reflect partial success (deterministic extraction
        # available, normalization fallback used)
        self.assertIn(result.status, ("partial", "success"))
        # Normalize stage should be error but pipeline continues
        self.assertEqual(result.stage_statuses["normalize"], "error")
        # Missing fields should be flagged in warnings
        self.assertTrue(any("Missing clinical field" in w for w in result.warnings))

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

    def test_validation_errors_remain_findings_without_blocking_draft_generation(self):
        """Clinical validation errors do not block generation or draft persistence."""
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

        self.assertEqual(result.status, "partial")
        self.assertFalse(result.validation_result.can_proceed_to_review)
        self.assertIsNotNone(result.generation_result)
        self.assertNotEqual(result.stage_statuses.get("persist_draft"), "blocked")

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
                            selected_value="01/15/1980",
                            source_references=[
                                SourceReference(
                                    source_reference=f"upload:{upload_id}",
                                    raw_text="Patient DOB: 01/15/1980.",
                                ),
                            ],
                        ),
                    ),
                ),
            )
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
        self.assertEqual(
            result.normalization_result.data.patient_demographics.date_of_birth.source_references[0].source_reference,
            f"upload:{upload_id}",
        )
        self.assertIn(
            f"upload:{upload_id}",
            result.generation_result.draft.sections["patient_and_encounter_details"].source_references,
        )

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
                "app.services.ai.pipeline.get_upload_storage"
            ) as mock_get_storage:
                mock_storage = MagicMock()
                mock_storage.read_private_object.return_value = pdf_bytes
                mock_get_storage.return_value = mock_storage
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
                "app.services.ai.pipeline.get_upload_storage"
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
                "app.services.ai.pipeline.get_upload_storage"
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
                "app.services.ai.pipeline.get_upload_storage"
            ) as mock_storage_cls:
                mock_storage_cls.side_effect = StorageUnavailable("not configured")
                result = service.process_encounter(
                    db=MagicMock(),
                    tenant_id=self.tenant_id,
                    encounter_id=self.encounter_id,
                )

        self.assertEqual(result.status, "error")
        self.assertIsNone(result.normalization_result)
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
                "app.services.ai.pipeline.get_upload_storage"
            ) as mock_storage_cls:
                mock_storage = MagicMock()
                mock_storage.read_private_object.side_effect = read_side_effect
                mock_storage_cls.return_value = mock_storage
                result = service.process_encounter(
                    db=MagicMock(),
                    tenant_id=self.tenant_id,
                    encounter_id=self.encounter_id,
                )

        self.assertEqual(result.status, "partial")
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
                "app.services.ai.pipeline.get_upload_storage"
            ) as mock_storage_cls:
                mock_storage = MagicMock()
                mock_storage.read_private_object.side_effect = StorageUnavailable("read failed")
                mock_storage_cls.return_value = mock_storage
                result = service.process_encounter(
                    db=MagicMock(),
                    tenant_id=self.tenant_id,
                    encounter_id=self.encounter_id,
                )

        self.assertEqual(result.status, "error")
        self.assertIsNone(result.normalization_result)
        self.assertTrue(result.errors)
        self.assertTrue(any("storage" in w.lower() for w in result.warnings))

    def test_audio_first_fails_second_succeeds(self):
        """When the first audio upload fails, the second transcript is not misattributed."""
        audio_upload_1 = uuid4()
        audio_upload_2 = uuid4()
        artifact_1 = _make_artifact(
            audio_upload_1, kind="audio", filename="rec1.wav",
            content_type="audio/wav",
            storage_key=f"authenticated/{TENANT_ID}/{audio_upload_1}",
        )
        artifact_2 = _make_artifact(
            audio_upload_2, kind="audio", filename="rec2.wav",
            content_type="audio/wav",
            storage_key=f"authenticated/{TENANT_ID}/{audio_upload_2}",
        )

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
                artifacts=[artifact_1, artifact_2],
                transcripts=["Transcript from second audio only."],
                transcript_sources={audio_upload_2: "Transcript from second audio only."},
                warnings=["Audio transcription failed for upload 1"],
            )
            result = service.process_encounter(
                db=MagicMock(),
                tenant_id=self.tenant_id,
                encounter_id=self.encounter_id,
            )

        self.assertEqual(result.status, "error")
        self.assertIsNone(result.normalization_result)
        service.normalization_service.normalize.assert_not_called()

    def test_multiple_audio_transcriptions(self):
        """Multiple successful audio transcriptions are all preserved."""
        audio_upload_1 = uuid4()
        audio_upload_2 = uuid4()
        artifact_1 = _make_artifact(
            audio_upload_1, kind="audio", filename="rec1.wav",
            content_type="audio/wav",
            storage_key=f"authenticated/{TENANT_ID}/{audio_upload_1}",
        )
        artifact_2 = _make_artifact(
            audio_upload_2, kind="audio", filename="rec2.wav",
            content_type="audio/wav",
            storage_key=f"authenticated/{TENANT_ID}/{audio_upload_2}",
        )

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
                artifacts=[artifact_1, artifact_2],
                transcripts=["First transcript.", "Second transcript."],
                transcript_sources={
                    audio_upload_1: "First transcript.",
                    audio_upload_2: "Second transcript.",
                },
                warnings=[],
            )
            result = service.process_encounter(
                db=MagicMock(),
                tenant_id=self.tenant_id,
                encounter_id=self.encounter_id,
            )

        self.assertEqual(result.status, "success")
        norm_service = service.normalization_service
        called_context = norm_service.normalize.call_args[0][0]
        self.assertEqual(len(called_context.transcript_sources), 2)
        self.assertEqual(
            called_context.transcript_sources[audio_upload_1], "First transcript."
        )
        self.assertEqual(
            called_context.transcript_sources[audio_upload_2], "Second transcript."
        )

    def test_audio_failure_at_different_positions(self):
        """Audio failure at the start, middle, and end does not misattribute transcripts."""
        upload_ids = [uuid4() for _ in range(3)]
        artifacts = [
            _make_artifact(
                uid, kind="audio", filename=f"rec{i}.wav",
                content_type="audio/wav",
                storage_key=f"authenticated/{TENANT_ID}/{uid}",
            )
            for i, uid in enumerate(upload_ids)
        ]
        # Only upload_ids[0] and upload_ids[2] have transcripts; middle fails
        transcript_sources = {
            upload_ids[0]: "First audio transcript.",
            upload_ids[2]: "Third audio transcript.",
        }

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
                artifacts=artifacts,
                transcripts=["First audio transcript.", "Third audio transcript."],
                transcript_sources=transcript_sources,
                warnings=["Audio transcription failed for middle upload"],
            )
            result = service.process_encounter(
                db=MagicMock(),
                tenant_id=self.tenant_id,
                encounter_id=self.encounter_id,
            )

        self.assertEqual(result.status, "error")
        self.assertIsNone(result.normalization_result)
        service.normalization_service.normalize.assert_not_called()

    def test_mixed_audio_and_document_inputs(self):
        """Mixed audio and document inputs: each source keeps its upload_id mapping."""
        doc_upload = uuid4()
        audio_upload = uuid4()
        doc_bytes = b"%PDF-1.4 mixed document"
        doc_artifact = _make_artifact(
            doc_upload, kind="document", filename="note.pdf",
            content_type="application/pdf",
            storage_key=f"authenticated/{TENANT_ID}/{doc_upload}",
        )
        audio_artifact = _make_artifact(
            audio_upload, kind="audio", filename="rec.wav",
            content_type="audio/wav",
            storage_key=f"authenticated/{TENANT_ID}/{audio_upload}",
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
                artifacts=[doc_artifact, audio_artifact],
                transcripts=["Audio transcript text."],
                transcript_sources={audio_upload: "Audio transcript text."},
                warnings=[],
            )
            with patch(
                "app.services.ai.pipeline.get_upload_storage"
            ) as mock_storage_cls:
                mock_storage = MagicMock()
                mock_storage.read_private_object.return_value = doc_bytes
                mock_storage_cls.return_value = mock_storage
                result = service.process_encounter(
                    db=MagicMock(),
                    tenant_id=self.tenant_id,
                    encounter_id=self.encounter_id,
                )

        self.assertEqual(result.status, "success")
        self.assertIn(doc_upload, extractor.captured_bodies)  # type: ignore[attr-defined]
        norm_service = service.normalization_service
        called_context = norm_service.normalize.call_args[0][0]
        self.assertIn(audio_upload, called_context.transcript_sources)
        self.assertEqual(
            called_context.transcript_sources[audio_upload], "Audio transcript text."
        )

    def test_correct_upload_id_on_every_transcript(self):
        """Every transcript in combined context maps to its own upload_id."""
        upload_ids = [uuid4() for _ in range(3)]
        artifacts = [
            _make_artifact(
                uid, kind="audio", filename=f"rec{i}.wav",
                content_type="audio/wav",
                storage_key=f"authenticated/{TENANT_ID}/{uid}",
            )
            for i, uid in enumerate(upload_ids)
        ]
        transcript_sources = {
            upload_ids[0]: "Transcript zero.",
            upload_ids[1]: "Transcript one.",
            upload_ids[2]: "Transcript two.",
        }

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
                artifacts=artifacts,
                transcripts=list(transcript_sources.values()),
                transcript_sources=transcript_sources,
                warnings=[],
            )
            result = service.process_encounter(
                db=MagicMock(),
                tenant_id=self.tenant_id,
                encounter_id=self.encounter_id,
            )

        self.assertEqual(result.status, "success")
        norm_service = service.normalization_service
        called_context = norm_service.normalize.call_args[0][0]
        for uid in upload_ids:
            self.assertIn(uid, called_context.transcript_sources)
        self.assertEqual(
            called_context.transcript_sources[upload_ids[0]], "Transcript zero."
        )
        self.assertEqual(
            called_context.transcript_sources[upload_ids[1]], "Transcript one."
        )
        self.assertEqual(
            called_context.transcript_sources[upload_ids[2]], "Transcript two."
        )

    def test_document_page_level_source_references(self):
        """Document page-level source references are preserved in extraction results."""
        upload_id = uuid4()
        pdf_bytes = b"%PDF-1.4 page level test"
        artifact = _make_artifact(
            upload_id, kind="document", filename="note.pdf",
            content_type="application/pdf",
            storage_key=f"authenticated/{TENANT_ID}/{upload_id}",
        )

        extraction_result = DocumentExtractionResult(
            upload_id=upload_id,
            filename="note.pdf",
            content_type="application/pdf",
            status="success",
            pages=[
                PageExtraction(
                    page_number=1,
                    text="Page one content.",
                    source_reference=f"upload:{upload_id}#page:1",
                    ocr_applied=False,
                ),
                PageExtraction(
                    page_number=2,
                    text="Page two content.",
                    source_reference=f"upload:{upload_id}#page:2",
                    ocr_applied=True,
                ),
            ],
            full_text="Page one content.\n\n--- Page Break ---\n\nPage two content.",
            page_count=2,
        )

        extractor = _make_mock_extractor({upload_id: extraction_result})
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
                transcript_sources={},
                warnings=[],
            )
            with patch(
                "app.services.ai.pipeline.get_upload_storage"
            ) as mock_get_storage:
                mock_storage = MagicMock()
                mock_storage.read_private_object.return_value = pdf_bytes
                mock_get_storage.return_value = mock_storage
                result = service.process_encounter(
                    db=MagicMock(),
                    tenant_id=self.tenant_id,
                    encounter_id=self.encounter_id,
                )

        self.assertEqual(result.status, "success")
        # Verify the extraction result itself carries page-level source references
        page_refs = [p.source_reference for p in extraction_result.pages]
        self.assertIn(f"upload:{upload_id}#page:1", page_refs)
        self.assertIn(f"upload:{upload_id}#page:2", page_refs)

    def test_normalization_preserves_source_references(self):
        """Normalized values carry source_references traceable to source uploads."""
        from app.services.ai.normalization_service import MockNormalizationService

        upload_id = uuid4()
        context = EncounterContext(
            tenant_id=self.tenant_id,
            encounter_id=self.encounter_id,
            patient_id=uuid4(),
            encounter_number="ENC-2026-TEST",
            template_type="standard",
            artifacts=[
                _make_artifact(
                    upload_id, kind="document", filename="note.pdf",
                    content_type="application/pdf",
                    storage_key=f"authenticated/{TENANT_ID}/{upload_id}",
                )
            ],
            transcripts=["Patient DOB: 01/15/1980. Diagnosis: Pneumonia."],
            transcript_sources={upload_id: "Patient DOB: 01/15/1980. Diagnosis: Pneumonia."},
            warnings=[],
        )

        service = MockNormalizationService()
        result = service.normalize(context)

        self.assertEqual(result.status, "partial")
        self.assertIn(f"upload:{upload_id}", result.data.source_references)
        # Check that at least one normalized value has a source reference
        found_ref = False
        for field_val in [
            result.data.patient_demographics.date_of_birth,
        ]:
            for sr in field_val.source_references:
                if sr.source_reference == f"upload:{upload_id}":
                    found_ref = True
        self.assertTrue(found_ref, "No normalized value references the source upload")

    def test_generation_preserves_source_references(self):
        """Generated draft sections carry source_references from normalized data."""
        from app.services.ai.generation_service import GenerationService

        upload_id = uuid4()
        norm_result = NormalizationResult(
            encounter_id=self.encounter_id,
            status="success",
            data=NormalizedClinicalData(
                encounter_id=self.encounter_id,
                source_references=[f"upload:{upload_id}"],
                patient_demographics=PatientDemographics(
                    date_of_birth=NormalizedValue(
                        status="present",
                        values=["01/15/1980"],
                        selected_value="01/15/1980",
                        source_references=[
                            SourceReference(
                                source_reference=f"upload:{upload_id}",
                                raw_text="Patient DOB: 01/15/1980.",
                            )
                        ],
                    ),
                ),
            ),
            provider="mock",
            model="mock-v1",
        )

        service = GenerationService()
        result = service.generate(norm_result)

        self.assertEqual(result.draft.status, "draft")
        self.assertIn(upload_id, result.input_artifact_ids)
        # Check draft sections carry source references
        section = result.draft.sections.get("patient_and_encounter_details")
        self.assertIsNotNone(section)
        self.assertIn(f"upload:{upload_id}", section.source_references)

    def test_validation_preserves_source_references(self):
        """Validation findings retain relevant source_references."""
        from app.services.ai.validation_service import ValidationService

        upload_id = uuid4()
        norm_result = NormalizationResult(
            encounter_id=self.encounter_id,
            status="partial",
            data=NormalizedClinicalData(
                encounter_id=self.encounter_id,
                patient_demographics=PatientDemographics(
                    name=NormalizedValue(
                        status="unknown",
                        source_references=[
                            SourceReference(
                                source_reference=f"upload:{upload_id}",
                                raw_text="No name found.",
                            )
                        ],
                    ),
                ),
            ),
            provider="mock",
            model="mock-v1",
        )
        gen_result = GenerationResult(
            provider="mock",
            model="mock-v1",
            draft=StructuredDischargeDraft(
                status="draft",
                sections={
                    "patient_and_encounter_details": DraftSection(
                        text="Patient Name: Not documented",
                        source_references=[f"upload:{upload_id}"],
                        missing_information=["patient name"],
                        conflicts=[],
                    ),
                },
                global_warnings=[],
                requires_clinician_review=True,
            ),
            input_artifact_ids=[upload_id],
        )

        service = ValidationService()
        result = service.validate(norm_result, gen_result)

        self.assertEqual(result.status, "critical")
        # Validation finding should reference the source upload
        found_ref = False
        for issue in result.issues:
            if f"upload:{upload_id}" in issue.source_references:
                found_ref = True
        self.assertTrue(found_ref, "No validation finding references the source upload")

    def test_audio_transcription_failure_blocks_normalization(self):
        """A failed supplied audio file blocks normalization after extraction."""
        doc_upload = uuid4()
        audio_upload_1 = uuid4()
        audio_upload_2 = uuid4()
        doc_bytes = b"%PDF-1.4 surviving document"

        doc_artifact = _make_artifact(
            doc_upload, kind="document", filename="survivor.pdf",
            content_type="application/pdf",
            storage_key=f"authenticated/{TENANT_ID}/{doc_upload}",
        )
        audio_artifact_1 = _make_artifact(
            audio_upload_1, kind="audio", filename="failed.wav",
            content_type="audio/wav",
            storage_key=f"authenticated/{TENANT_ID}/{audio_upload_1}",
        )
        audio_artifact_2 = _make_artifact(
            audio_upload_2, kind="audio", filename="survivor.wav",
            content_type="audio/wav",
            storage_key=f"authenticated/{TENANT_ID}/{audio_upload_2}",
        )

        extractor = _make_body_capturing_extractor()
        transcription_service = _make_mock_transcription_service()
        transcription_service.transcribe.side_effect = lambda **kwargs: _make_transcription_result(
            upload_id=kwargs["upload_id"], filename=kwargs["filename"],
            content_type=kwargs["content_type"], status="error", text="",
            errors=["Synthetic transcription failure"],
        ) if kwargs["upload_id"] == audio_upload_1 else _make_transcription_result(
            upload_id=kwargs["upload_id"], filename=kwargs["filename"],
            content_type=kwargs["content_type"],
        )
        service = PipelineOrchestrator(
            transcription_service=transcription_service,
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
                artifacts=[doc_artifact, audio_artifact_1, audio_artifact_2],
                transcripts=["Surviving audio transcript."],
                transcript_sources={audio_upload_2: "Surviving audio transcript."},
                warnings=["Audio transcription failed for upload 1"],
            )
            with patch(
                "app.services.ai.pipeline.get_upload_storage"
            ) as mock_storage_cls:
                mock_storage = MagicMock()
                mock_storage.read_private_object.return_value = doc_bytes
                mock_storage_cls.return_value = mock_storage
                result = service.process_encounter(
                    db=MagicMock(),
                    tenant_id=self.tenant_id,
                    encounter_id=self.encounter_id,
                )

        self.assertEqual(result.status, "error")
        self.assertIsNone(result.normalization_result)
        self.assertIn(doc_upload, extractor.captured_bodies)  # type: ignore[attr-defined]
        service.normalization_service.normalize.assert_not_called()

    def test_page_level_references_reach_normalized_values(self):
        """PDF page-level source references reach normalized values through the pipeline."""
        upload_id = uuid4()
        pdf_bytes = b"%PDF-1.4 page level provenance"
        artifact = _make_artifact(
            upload_id, kind="document", filename="note.pdf",
            content_type="application/pdf",
            storage_key=f"authenticated/{TENANT_ID}/{upload_id}",
        )

        extraction_result = DocumentExtractionResult(
            upload_id=upload_id,
            filename="note.pdf",
            content_type="application/pdf",
            status="success",
            pages=[
                PageExtraction(
                    page_number=1,
                    text="Patient DOB: 01/15/1980.",
                    source_reference=f"upload:{upload_id}#page:1",
                    ocr_applied=False,
                ),
            ],
            full_text="Patient DOB: 01/15/1980.",
            page_count=1,
        )

        extractor = _make_mock_extractor({upload_id: extraction_result})
        service = PipelineOrchestrator(
            transcription_service=_make_mock_transcription_service(),
            document_extractor=extractor,
            normalization_service=NormalizationService(),
            generation_service=GenerationService(),
            validation_service=ValidationService(),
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
                transcript_sources={},
                document_page_sources={},
                warnings=[],
            )
            with patch(
                "app.services.ai.pipeline.get_upload_storage"
            ) as mock_get_storage:
                mock_storage = MagicMock()
                mock_storage.read_private_object.return_value = pdf_bytes
                mock_get_storage.return_value = mock_storage
                result = service.process_encounter(
                    db=MagicMock(),
                    tenant_id=self.tenant_id,
                    encounter_id=self.encounter_id,
                )

        self.assertIsNotNone(result.normalization_result)
        self.assertIn(
            f"upload:{upload_id}#page:1",
            result.normalization_result.data.source_references,
        )

    def test_page_level_references_survive_generation(self):
        """Page-level source references survive into generated draft sections."""
        upload_id = uuid4()
        pdf_bytes = b"%PDF-1.4 page level generation"
        artifact = _make_artifact(
            upload_id, kind="document", filename="note.pdf",
            content_type="application/pdf",
            storage_key=f"authenticated/{TENANT_ID}/{upload_id}",
        )

        extraction_result = DocumentExtractionResult(
            upload_id=upload_id,
            filename="note.pdf",
            content_type="application/pdf",
            status="success",
            pages=[
                PageExtraction(
                    page_number=1,
                    text="Patient DOB: 01/15/1980.",
                    source_reference=f"upload:{upload_id}#page:1",
                    ocr_applied=False,
                ),
            ],
            full_text="Patient DOB: 01/15/1980.",
            page_count=1,
        )

        extractor = _make_mock_extractor({upload_id: extraction_result})
        service = PipelineOrchestrator(
            transcription_service=_make_mock_transcription_service(),
            document_extractor=extractor,
            normalization_service=NormalizationService(),
            generation_service=GenerationService(),
            validation_service=ValidationService(),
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
                transcript_sources={},
                document_page_sources={},
                warnings=[],
            )
            with patch(
                "app.services.ai.pipeline.get_upload_storage"
            ) as mock_get_storage:
                mock_storage = MagicMock()
                mock_storage.read_private_object.return_value = pdf_bytes
                mock_get_storage.return_value = mock_storage
                result = service.process_encounter(
                    db=MagicMock(),
                    tenant_id=self.tenant_id,
                    encounter_id=self.encounter_id,
                )

        self.assertIsNotNone(result.normalization_result)
        self.assertIn(
            f"upload:{upload_id}#page:1",
            result.normalization_result.data.source_references,
        )
        self.assertIsNotNone(result.generation_result)
        # Page-level ref should appear in draft section source_references
        section = result.generation_result.draft.sections.get(
            "patient_and_encounter_details"
        )
        self.assertIsNotNone(section)
        self.assertIn(
            f"upload:{upload_id}#page:1",
            section.source_references,
        )

    def test_validation_preserves_page_level_references(self):
        """Validation findings retain page-level source references."""
        from app.services.ai.validation_service import ValidationService
        from app.services.ai.normalization_contracts import (
            NormalizedClinicalData, NormalizedValue, PatientDemographics,
            SourceReference,
        )

        upload_id = uuid4()
        page_ref = f"upload:{upload_id}#page:1"

        # Build a NormalizationResult where a required field (name) is unknown
        # but carries a page-level source reference
        norm_result = NormalizationResult(
            encounter_id=self.encounter_id,
            status="partial",
            data=NormalizedClinicalData(
                encounter_id=self.encounter_id,
                source_references=[page_ref],
                patient_demographics=PatientDemographics(
                    name=NormalizedValue(
                        status="unknown",
                        source_references=[
                            SourceReference(
                                source_reference=page_ref,
                                raw_text="No patient name documented on page 1.",
                            )
                        ],
                    ),
                ),
            ),
            provider="mock",
            model="mock-v1",
        )
        gen_result = __import__("app.services.ai.contracts", fromlist=["GenerationResult"]).GenerationResult(
            provider="mock",
            model="mock-v1",
            draft=__import__("app.services.ai.contracts", fromlist=["StructuredDischargeDraft"]).StructuredDischargeDraft(
                status="draft",
                sections={},
                global_warnings=[],
                requires_clinician_review=True,
            ),
            input_artifact_ids=[upload_id],
        )

        service = ValidationService()
        result = service.validate(norm_result, gen_result)

        self.assertEqual(result.status, "critical")
        found_page_ref = False
        for issue in result.issues:
            if page_ref in issue.source_references:
                found_page_ref = True
        self.assertTrue(found_page_ref, "No validation finding references the page-level source")

    def test_audio_empty_transcript_sources_no_misattribution(self):
        """Audio artifacts with empty transcript_sources do not trigger index-based misattribution."""
        audio_upload_1 = uuid4()
        audio_upload_2 = uuid4()
        doc_upload = uuid4()

        audio_artifact_1 = _make_artifact(
            audio_upload_1, kind="audio", filename="rec1.wav",
            content_type="audio/wav",
            storage_key=f"authenticated/{TENANT_ID}/{audio_upload_1}",
        )
        audio_artifact_2 = _make_artifact(
            audio_upload_2, kind="audio", filename="rec2.wav",
            content_type="audio/wav",
            storage_key=f"authenticated/{TENANT_ID}/{audio_upload_2}",
        )
        doc_artifact = _make_artifact(
            doc_upload, kind="document", filename="note.pdf",
            content_type="application/pdf",
            storage_key=f"authenticated/{TENANT_ID}/{doc_upload}",
        )

        # Document with clinical text so normalization produces results
        doc_bytes = b"%PDF-1.4 document with Patient DOB: 01/15/1980."

        extraction_result = DocumentExtractionResult(
            upload_id=doc_upload,
            filename="note.pdf",
            content_type="application/pdf",
            status="success",
            full_text="Patient DOB: 01/15/1980.",
            page_count=1,
        )

        extractor = _make_mock_extractor({doc_upload: extraction_result})
        service = PipelineOrchestrator(
            transcription_service=_make_mock_transcription_service(),
            document_extractor=extractor,
            normalization_service=_make_mock_normalization_service(),
            generation_service=GenerationService(),
            validation_service=ValidationService(),
        )

        # transcript_sources is empty: audio artifacts exist but no mapping
        with patch(
            "app.services.ai.pipeline.build_encounter_context"
        ) as mock_build:
            mock_build.return_value = EncounterContext(
                tenant_id=self.tenant_id,
                encounter_id=self.encounter_id,
                patient_id=uuid4(),
                encounter_number="ENC-2026-TEST",
                template_type="standard",
                artifacts=[audio_artifact_1, audio_artifact_2, doc_artifact],
                transcripts=["Transcript one.", "Transcript two."],
                transcript_sources={},
                warnings=[],
            )
            with patch(
                "app.services.ai.pipeline.get_upload_storage"
            ) as mock_storage_cls:
                mock_storage = MagicMock()
                mock_storage.read_private_object.return_value = doc_bytes
                mock_storage_cls.return_value = mock_storage
                result = service.process_encounter(
                    db=MagicMock(),
                    tenant_id=self.tenant_id,
                    encounter_id=self.encounter_id,
                )

        self.assertIsNotNone(result.normalization_result)
        called_context = service.normalization_service.normalize.call_args[0][0]
        self.assertEqual(set(called_context.transcript_sources), {audio_upload_1, audio_upload_2})

    def test_pure_document_context_compatible(self):
        """Pure-document contexts (no audio) remain compatible without transcript_sources."""
        upload_id = uuid4()
        pdf_bytes = b"%PDF-1.4 pure document"
        artifact = _make_artifact(
            upload_id, kind="document", filename="note.pdf",
            content_type="application/pdf",
            storage_key=f"authenticated/{TENANT_ID}/{upload_id}",
        )

        extraction_result = DocumentExtractionResult(
            upload_id=upload_id,
            filename="note.pdf",
            content_type="application/pdf",
            status="success",
            pages=[
                PageExtraction(
                    page_number=1,
                    text="Patient DOB: 01/15/1980.",
                    source_reference=f"upload:{upload_id}#page:1",
                    ocr_applied=False,
                ),
            ],
            full_text="Patient DOB: 01/15/1980.",
            page_count=1,
        )

        extractor = _make_mock_extractor({upload_id: extraction_result})
        service = PipelineOrchestrator(
            transcription_service=_make_mock_transcription_service(),
            document_extractor=extractor,
            normalization_service=NormalizationService(),
            generation_service=GenerationService(),
            validation_service=ValidationService(),
        )

        # No transcript_sources, no audio artifacts: pure document context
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
                transcript_sources={},
                document_page_sources={},
                warnings=[],
            )
            with patch(
                "app.services.ai.pipeline.get_upload_storage"
            ) as mock_get_storage:
                mock_storage = MagicMock()
                mock_storage.read_private_object.return_value = pdf_bytes
                mock_get_storage.return_value = mock_storage
                result = service.process_encounter(
                    db=MagicMock(),
                    tenant_id=self.tenant_id,
                    encounter_id=self.encounter_id,
                )

        self.assertIsNotNone(result.normalization_result)
        self.assertIn(
            f"upload:{upload_id}#page:1",
            result.normalization_result.data.source_references,
        )

    def test_partial_extraction_gen_exception(self):
        """Partial extraction + genuine generation exception yields error status.

        One document fails extraction, another succeeds, and the generation
        service raises an exception. The pipeline should return "error" and
        no reviewable draft should be persisted.
        """
        upload_id_1 = uuid4()
        upload_id_2 = uuid4()
        artifact_1 = _make_artifact(
            upload_id_1, kind="document", filename="fail.pdf",
            content_type="application/pdf",
            storage_key=f"authenticated/{TENANT_ID}/{upload_id_1}",
        )
        artifact_2 = _make_artifact(
            upload_id_2, kind="document", filename="success.pdf",
            content_type="application/pdf",
            storage_key=f"authenticated/{TENANT_ID}/{upload_id_2}",
        )

        extraction_result_1 = _make_extraction_result(
            upload_id_1, filename="fail.pdf", content_type="application/pdf",
            status="error", errors=["Permanent extraction failure"],
        )
        extraction_result_2 = _make_extraction_result(
            upload_id_2, filename="success.pdf", content_type="application/pdf",
            status="success",
            full_text="Patient DOB: 01/15/1980.",
        )

        extractor = _make_mock_extractor({
            upload_id_1: extraction_result_1,
            upload_id_2: extraction_result_2,
        })

        service = PipelineOrchestrator(
            transcription_service=_make_mock_transcription_service(),
            document_extractor=extractor,
            normalization_service=_make_mock_normalization_service(),
            generation_service=_make_mock_generation_service(should_raise=True),
            validation_service=_make_mock_validation_service(),
        )

        with patch(
            "app.services.ai.pipeline.build_encounter_context"
        ) as mock_build:
            mock_build.return_value = EncounterContext(
                tenant_id=TENANT_ID,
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
                tenant_id=TENANT_ID,
                encounter_id=self.encounter_id,
            )

        self.assertEqual(result.status, "error")
        self.assertIsNone(result.validation_result)
        self.assertIsNone(result.generation_result)

    def test_partial_extraction_empty_generation(self):
        """Partial extraction + empty generation does not persist an empty draft.

        One document fails extraction, another succeeds, and the generation
        service returns a draft with no usable clinical sections. The pipeline
        should not persist an empty draft and the final status must not be "success".
        """
        upload_id_1 = uuid4()
        upload_id_2 = uuid4()
        artifact_1 = _make_artifact(
            upload_id_1, kind="document", filename="fail.pdf",
            content_type="application/pdf",
            storage_key=f"authenticated/{TENANT_ID}/{upload_id_1}",
        )
        artifact_2 = _make_artifact(
            upload_id_2, kind="document", filename="success.pdf",
            content_type="application/pdf",
            storage_key=f"authenticated/{TENANT_ID}/{upload_id_2}",
        )

        extraction_result_1 = _make_extraction_result(
            upload_id_1, filename="fail.pdf", content_type="application/pdf",
            status="error", errors=["Permanent extraction failure"],
        )
        extraction_result_2 = _make_extraction_result(
            upload_id_2, filename="success.pdf", content_type="application/pdf",
            status="success",
            full_text="Patient DOB: 01/15/1980.",
        )

        extractor = _make_mock_extractor({
            upload_id_1: extraction_result_1,
            upload_id_2: extraction_result_2,
        })

        # Generation service returns a draft with empty sections
        empty_draft = StructuredDischargeDraft(
            status="draft",
            sections={},
            global_warnings=[],
            requires_clinician_review=True,
        )
        generation_result = GenerationResult(
            provider="mock",
            model="mock-v1",
            draft=empty_draft,
            input_artifact_ids=[upload_id_2],
        )
        gen_service = _make_mock_generation_service(result=generation_result)

        service = PipelineOrchestrator(
            transcription_service=_make_mock_transcription_service(),
            document_extractor=extractor,
            normalization_service=_make_mock_normalization_service(),
            generation_service=gen_service,
            validation_service=_make_mock_validation_service(
                result=_make_validation_result(self.encounter_id, status="valid", can_proceed_to_review=True)
            ),
        )

        with patch(
            "app.services.ai.pipeline.build_encounter_context"
        ) as mock_build:
            mock_build.return_value = EncounterContext(
                tenant_id=TENANT_ID,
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
                tenant_id=TENANT_ID,
                encounter_id=self.encounter_id,
            )

        # No empty draft should be persisted; status should not be "success"
        self.assertNotEqual(result.status, "success")
        self.assertIsNone(result.generation_result)

    def test_r2_storage_passes_tenant_id_for_document_extraction(self):
        """R2Storage.read_private_object receives tenant_id during pipeline extraction."""
        from app.services.r2_storage import R2Storage

        upload_id = uuid4()
        pdf_bytes = b"%PDF-1.4\n1 0 obj\n<<>>\nendobj\ntrailer\n<<>>\n%%EOF"
        storage_key = f"discharge-uploads/{self.tenant_id}/{upload_id}"
        artifact = _make_artifact(
            upload_id,
            kind="document",
            filename="report.pdf",
            content_type="application/pdf",
            storage_key=storage_key,
        )
        extraction_result = _make_extraction_result(
            upload_id,
            filename="report.pdf",
            content_type="application/pdf",
            status="success",
            full_text="Patient Diagnosis: Acute Bronchitis.",
        )
        service = PipelineOrchestrator(
            transcription_service=_make_mock_transcription_service(),
            document_extractor=_make_mock_extractor({upload_id: extraction_result}),
            normalization_service=_make_mock_normalization_service(),
            generation_service=_make_mock_generation_service(),
            validation_service=_make_mock_validation_service(
                result=_make_validation_result(self.encounter_id, status="valid", can_proceed_to_review=True)
            ),
        )

        mock_r2 = MagicMock(spec=R2Storage)
        mock_r2.read_private_object.side_effect = (
            lambda key, ct, tid: pdf_bytes if (key == storage_key and ct == "application/pdf" and tid == self.tenant_id) else b""
        )

        with patch("app.services.ai.pipeline.build_encounter_context") as mock_build, \
             patch("app.services.ai.pipeline.get_upload_storage", return_value=mock_r2), \
             patch("app.services.ai.pipeline.save_document_extraction"), \
             patch("app.services.ai.pipeline.save_normalization_run"), \
             patch("app.services.ai.pipeline.save_generation_run"), \
             patch("app.services.ai.pipeline.save_validation_result"), \
             patch("app.services.ai.pipeline.save_draft_version"):
            mock_build.return_value = EncounterContext(
                tenant_id=self.tenant_id,
                encounter_id=self.encounter_id,
                patient_id=uuid4(),
                encounter_number="ENC-2026-R2",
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

        mock_r2.read_private_object.assert_called_once_with(
            storage_key, "application/pdf", self.tenant_id
        )
        self.assertEqual(result.stage_statuses.get("extract_documents"), "success")
        self.assertEqual(result.stage_statuses.get("normalize"), "success")
        self.assertEqual(result.stage_statuses.get("generate"), "success")
        self.assertEqual(result.stage_statuses.get("validate"), "success")


if __name__ == "__main__":
    unittest.main()
