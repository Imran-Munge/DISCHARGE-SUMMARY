from __future__ import annotations

from app.services.ai.document_extractor import DocumentExtractorService
from app.services.ai.generation_service import GenerationService
from app.services.ai.mock_transcription_provider import MockTranscriptionProvider
from app.services.ai.normalization_service import MockNormalizationService
from app.services.ai.pipeline import PipelineOrchestrator
from app.services.ai.transcription_service import TranscriptionService
from app.services.ai.validation_service import ValidationService


def get_transcription_service() -> TranscriptionService:
    """Provide a TranscriptionService backed by the mock transcription provider.

    The mock provider makes no network calls and transcribes no real audio.
    A configured, approved transcription provider is required for production.
    """
    return TranscriptionService(provider=MockTranscriptionProvider())


def get_document_extractor() -> DocumentExtractorService:
    """Provide a DocumentExtractorService for PDF and DOCX extraction.

    No OCR service is wired by default; scanned PDFs will fall back to
    native text extraction or report unsupported status.
    """
    return DocumentExtractorService()


def get_normalization_service() -> MockNormalizationService:
    """Provide the mock clinical normalization service.

    Uses deterministic regex extraction. Makes no network calls and contains
    no clinical knowledge - safe for tests and local development.
    """
    return MockNormalizationService()


def get_generation_service() -> GenerationService:
    """Provide the mock draft generation service.

    Builds structured draft sections from normalized data. Always emits
    status "draft" - never "approved" or "final".
    """
    return GenerationService()


def get_validation_service() -> ValidationService:
    """Provide the clinical validation service.

    Validates normalized data and generated drafts, classifying issues by
    severity. Never auto-approves or bypasses validation.
    """
    return ValidationService()


def get_pipeline_orchestrator(
    transcription_service=None,
    document_extractor=None,
    normalization_service=None,
    generation_service=None,
    validation_service=None,
) -> PipelineOrchestrator:
    """Compose a PipelineOrchestrator from injected AI services.

    Each parameter defaults to a freshly constructed service instance so the
    dependency can be used standalone in FastAPI `Depends()`. Individual
    services can be overridden in tests via FastAPI's `app.dependency_overrides`
    or by passing explicit instances.
    """
    if transcription_service is None:
        transcription_service = get_transcription_service()
    if document_extractor is None:
        document_extractor = get_document_extractor()
    if normalization_service is None:
        normalization_service = get_normalization_service()
    if generation_service is None:
        generation_service = get_generation_service()
    if validation_service is None:
        validation_service = get_validation_service()

    return PipelineOrchestrator(
        transcription_service=transcription_service,
        document_extractor=document_extractor,
        normalization_service=normalization_service,
        generation_service=generation_service,
        validation_service=validation_service,
    )
