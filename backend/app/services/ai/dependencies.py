from __future__ import annotations

from app.services.ai.discharge_extractor import DischargeSummaryExtractorService, create_discharge_extractor_service
from app.services.ai.document_extractor import DocumentExtractorService
from app.services.ai.generation_service import GenerationService
from app.services.ai.mock_transcription_provider import MockTranscriptionProvider
from app.services.ai.normalization_service import MockNormalizationService
from app.services.ai.pipeline import PipelineOrchestrator
from app.services.ai.transcription_service import TranscriptionService
from app.services.ai.tesseract_ocr import TesseractOcrService
from app.services.ai.validation_service import ValidationService
from app.core.config import settings


def _should_use_real_providers() -> bool:
    """Return True when real AI providers should be activated.

    Real providers are active when APP_ENV=production OR when
    AI_ENABLE_REAL_PROVIDERS=True is set explicitly.
    """
    return settings.APP_ENV.lower() == "production" or settings.AI_ENABLE_REAL_PROVIDERS


def _reset_env() -> None:
    """Reset all AI provider settings to defaults (mock-only).

    Used in tests to ensure a clean state regardless of environment variables
    configured in .env (e.g., AI_ENABLE_REAL_PROVIDERS=true, OPENROUTER_API_KEY set).
    """
    settings.AI_PROVIDER = "mock"
    settings.AI_TRANSCRIPTION_PROVIDER = "mock"
    settings.AI_NORMALIZATION_PROVIDER = "mock"
    settings.AI_GENERATION_PROVIDER = "mock"
    setattr(settings, "AI_VALIDATION_PROVIDER", "mock")
    setattr(settings, "AI_ENABLE_REAL_PROVIDERS", False)
    setattr(settings, "AI_ANTHROPIC_API_KEY", "")
    setattr(settings, "AI_OPENAI_API_KEY", "")
    setattr(settings, "OPENROUTER_API_KEY", "")
    setattr(settings, "GROQ_API_KEY", "")
    setattr(settings, "CEREBRAS_API_KEY", "")
    setattr(settings, "ANTHROPIC_API_KEY", "")
    setattr(settings, "ANTHROPIC_MODEL", "claude-3-5-sonnet-20241022")


def _require_ai_credentials(provider_name: str, api_key: str | None) -> None:
    """Raise a clear error when a real provider is configured but
    its API key is missing. Applies when real providers are enabled
    (APP_ENV=production or AI_ENABLE_REAL_PROVIDERS=True)."""
    if _should_use_real_providers() and provider_name != "mock" and not api_key:
        raise ValueError(
            f"AI provider '{provider_name}' is configured but its API key "
            "is not set. Set the corresponding AI_*_API_KEY environment variable, or "
            "switch to the mock provider (AI_*_PROVIDER=mock)."
        )


def _import_providers_real():
    """Lazily import providers_real module to avoid top-level dependency on
    anthropic, openai, etc. SDKs. Returns the module object."""
    import importlib
    return importlib.import_module("app.services.ai.providers_real")


def get_transcription_service() -> TranscriptionService:
    """Provide a TranscriptionService.

    Uses a real OpenAI Whisper provider when AI_TRANSCRIPTION_PROVIDER is
    configured with credentials and real providers are enabled
    (APP_ENV=production or AI_ENABLE_REAL_PROVIDERS=True); otherwise falls back
    to the mock provider.
    """
    if _should_use_real_providers():
        provider_name = settings.AI_TRANSCRIPTION_PROVIDER or settings.AI_PROVIDER or "mock"
        providers = _import_providers_real()
        if provider_name == "openai":
            _require_ai_credentials("openai", settings.AI_OPENAI_API_KEY)
            if settings.AI_OPENAI_API_KEY:
                return TranscriptionService(provider=providers.OpenAITranscriptionProvider())
        if provider_name == "groq":
            _require_ai_credentials("groq", settings.GROQ_API_KEY)
            if settings.GROQ_API_KEY:
                return TranscriptionService(provider=providers.GroqTranscriptionProvider())
    return TranscriptionService(provider=MockTranscriptionProvider())


def get_document_extractor() -> DocumentExtractorService:
    """Provide a DocumentExtractorService for PDF and DOCX extraction.

    Use Tesseract OCR when its system binary is available. OCR failures stay
    in the extraction result and do not bypass clinical validation.
    """
    return DocumentExtractorService(ocr_service=TesseractOcrService())


def get_discharge_extractor_service() -> DischargeSummaryExtractorService:
    """Provide a DischargeSummaryExtractorService for document-to-summary extraction.

    Uses deterministic Python extraction mapper with pyMuPDF and Tesseract OCR.
    Never requires Anthropic SDK or any external AI provider.
    Falls back to mock-like service when OCR is unavailable.
    """
    # Always use the deterministic Python-first extraction mapper.
    # No Anthropic SDK or API key is required.
    return create_discharge_extractor_service(ocr_service=TesseractOcrService())


def get_normalization_service():
    """Provide a clinical normalization service.

    Uses a real provider when configured with credentials and real providers
    are enabled (APP_ENV=production or AI_ENABLE_REAL_PROVIDERS=True);
    otherwise falls back to the mock service.
    Supported provider names: "anthropic", "openrouter", "groq", "mock".
    When real providers are enabled, a configured real provider with missing
    credentials raises an error instead of silently falling back to mock.
    """
    if _should_use_real_providers():
        provider_name = settings.AI_NORMALIZATION_PROVIDER or settings.AI_PROVIDER or "mock"
        providers = _import_providers_real()
        if provider_name == "anthropic":
            _require_ai_credentials("anthropic", settings.AI_ANTHROPIC_API_KEY)
            if settings.AI_ANTHROPIC_API_KEY:
                return providers.AnthropicNormalizationProvider()
        if provider_name == "openrouter":
            _require_ai_credentials("openrouter", settings.OPENROUTER_API_KEY)
            if settings.OPENROUTER_API_KEY:
                return providers.OpenRouterNormalizationProvider()
        if provider_name == "groq":
            _require_ai_credentials("groq", settings.GROQ_API_KEY)
            if settings.GROQ_API_KEY:
                return providers.GroqNormalizationProvider()
    return MockNormalizationService()


def get_generation_service():
    """Provide a draft generation service.

    Uses a real provider when configured with credentials and real providers
    are enabled (APP_ENV=production or AI_ENABLE_REAL_PROVIDERS=True);
    otherwise falls back to the mock service.
    Supported provider names: "anthropic", "openrouter", "groq", "mock".
    Always emits status "draft" - never "approved" or "final".
    When real providers are enabled, a configured real provider with missing
    credentials raises an error instead of silently falling back to mock.
    """
    if _should_use_real_providers():
        provider_name = settings.AI_GENERATION_PROVIDER or settings.AI_PROVIDER or "mock"
        providers = _import_providers_real()
        if provider_name == "anthropic":
            _require_ai_credentials("anthropic", settings.AI_ANTHROPIC_API_KEY)
            if settings.AI_ANTHROPIC_API_KEY:
                return providers.AnthropicGenerationProvider()
        if provider_name == "openrouter":
            _require_ai_credentials("openrouter", settings.OPENROUTER_API_KEY)
            if settings.OPENROUTER_API_KEY:
                return providers.OpenRouterGenerationProvider()
        if provider_name == "groq":
            _require_ai_credentials("groq", settings.GROQ_API_KEY)
            if settings.GROQ_API_KEY:
                return providers.GroqGenerationProvider()
    return GenerationService()


def get_validation_service() -> ValidationService:
    """Provide the clinical validation service.

    Validates normalized data and generated drafts, classifying issues by
    severity. Never auto-approves or bypasses validation.
    """
    return ValidationService()


def get_deterministic_pipeline_orchestrator() -> PipelineOrchestrator:
    """Build the local Python-first pipeline used by the batch worker.

    This composition deliberately bypasses real-provider routing. Batch
    processing must remain deterministic and must not make external AI API
    calls, including when the worker runs with APP_ENV=production.
    """
    return PipelineOrchestrator(
        transcription_service=TranscriptionService(provider=MockTranscriptionProvider()),
        document_extractor=DocumentExtractorService(ocr_service=TesseractOcrService()),
        normalization_service=MockNormalizationService(),
        generation_service=GenerationService(),
        validation_service=ValidationService(),
    )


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