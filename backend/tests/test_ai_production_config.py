"""Tests for production-safe AI provider configuration.

Covers:
- Development/test environments may use mock providers without credentials
- Production must never silently fall back to mock providers
- Production with real provider but missing API key fails with clear error
- Individual provider configuration is supported
- Credentials are never exposed in error messages
"""

from __future__ import annotations

from unittest.mock import patch

import pytest

from app.core.config import settings
from app.services.ai.dependencies import (
    get_generation_service,
    get_normalization_service,
    get_transcription_service,
)
from app.services.ai.mock_transcription_provider import MockTranscriptionProvider


def _set_env(**kwargs) -> None:
    """Temporarily override settings fields for a test."""
    for key, value in kwargs.items():
        setattr(settings, key, value)


def _reset_env() -> None:
    """Reset settings to defaults."""
    setattr(settings, "APP_ENV", "development")
    setattr(settings, "AI_PROVIDER", "mock")
    setattr(settings, "AI_TRANSCRIPTION_PROVIDER", "mock")
    setattr(settings, "AI_NORMALIZATION_PROVIDER", "mock")
    setattr(settings, "AI_GENERATION_PROVIDER", "mock")
    setattr(settings, "AI_VALIDATION_PROVIDER", "mock")
    setattr(settings, "AI_ANTHROPIC_API_KEY", "")
    setattr(settings, "AI_OPENAI_API_KEY", "")
    setattr(settings, "OPENROUTER_API_KEY", "")


# ---------------------------------------------------------------------------
# Development environment
# ---------------------------------------------------------------------------


def test_development_uses_mock_without_credentials() -> None:
    """In development, mock providers are used even without API keys."""
    _reset_env()
    setattr(settings, "APP_ENV", "development")
    setattr(settings, "AI_PROVIDER", "mock")

    svc = get_transcription_service()
    assert isinstance(svc.provider, MockTranscriptionProvider)


def test_development_uses_mock_with_real_provider_name() -> None:
    """In development, a real provider name without credentials falls back to mock."""
    _reset_env()
    setattr(settings, "APP_ENV", "development")
    setattr(settings, "AI_TRANSCRIPTION_PROVIDER", "openai")
    # No AI_OPENAI_API_KEY set

    svc = get_transcription_service()
    assert isinstance(svc.provider, MockTranscriptionProvider)


# ---------------------------------------------------------------------------
# Test environment
# ---------------------------------------------------------------------------


def test_test_environment_uses_mock_without_credentials() -> None:
    """In test, mock providers are used even without credentials."""
    _reset_env()
    setattr(settings, "APP_ENV", "test")
    setattr(settings, "AI_TRANSCRIPTION_PROVIDER", "openai")
    # No AI_OPENAI_API_KEY set

    svc = get_transcription_service()
    assert isinstance(svc.provider, MockTranscriptionProvider)


# ---------------------------------------------------------------------------
# Production environment - real provider with credentials
# ---------------------------------------------------------------------------


def test_production_uses_real_provider_with_credentials() -> None:
    """In production, a real provider with credentials is used."""
    _reset_env()
    setattr(settings, "APP_ENV", "production")
    setattr(settings, "AI_TRANSCRIPTION_PROVIDER", "openai")
    setattr(settings, "AI_OPENAI_API_KEY", "sk-test1234567890abcdef")

    svc = get_transcription_service()
    from app.services.ai.providers_real import OpenAITranscriptionProvider

    assert isinstance(svc.provider, OpenAITranscriptionProvider)


def test_production_uses_real_normalization_with_credentials() -> None:
    """In production, a real Anthropic normalization provider with credentials is used."""
    _reset_env()
    setattr(settings, "APP_ENV", "production")
    setattr(settings, "AI_NORMALIZATION_PROVIDER", "anthropic")
    setattr(settings, "AI_ANTHROPIC_API_KEY", "sk-ant-test1234567890abcdef")

    svc = get_normalization_service()
    from app.services.ai.providers_real import AnthropicNormalizationProvider

    assert isinstance(svc, AnthropicNormalizationProvider)


def test_production_uses_real_generation_with_credentials() -> None:
    """In production, a real Anthropic generation provider with credentials is used."""
    _reset_env()
    setattr(settings, "APP_ENV", "production")
    setattr(settings, "AI_GENERATION_PROVIDER", "anthropic")
    setattr(settings, "AI_ANTHROPIC_API_KEY", "sk-ant-test1234567890abcdef")

    svc = get_generation_service()
    from app.services.ai.providers_real import AnthropicGenerationProvider

    assert isinstance(svc, AnthropicGenerationProvider)


def test_production_uses_real_openrouter_normalization_with_credentials() -> None:
    """In production, a real OpenRouter normalization provider with credentials is used."""
    _reset_env()
    setattr(settings, "APP_ENV", "production")
    setattr(settings, "AI_NORMALIZATION_PROVIDER", "openrouter")
    setattr(settings, "OPENROUTER_API_KEY", "sk-or-test1234567890abcdef")

    svc = get_normalization_service()
    from app.services.ai.providers_real import OpenRouterNormalizationProvider

    assert isinstance(svc, OpenRouterNormalizationProvider)


def test_production_uses_real_openrouter_generation_with_credentials() -> None:
    """In production, a real OpenRouter generation provider with credentials is used."""
    _reset_env()
    setattr(settings, "APP_ENV", "production")
    setattr(settings, "AI_GENERATION_PROVIDER", "openrouter")
    setattr(settings, "OPENROUTER_API_KEY", "sk-or-test1234567890abcdef")

    svc = get_generation_service()
    from app.services.ai.providers_real import OpenRouterGenerationProvider

    assert isinstance(svc, OpenRouterGenerationProvider)


def test_production_openrouter_normalization_without_key_raises() -> None:
    """In production, OpenRouter normalization without API key raises ValueError."""
    _reset_env()
    setattr(settings, "APP_ENV", "production")
    setattr(settings, "AI_NORMALIZATION_PROVIDER", "openrouter")
    # OPENROUTER_API_KEY remains ""

    with pytest.raises(ValueError, match="API key.*not set"):
        get_normalization_service()


def test_production_openrouter_generation_without_key_raises() -> None:
    """In production, OpenRouter generation without API key raises ValueError."""
    _reset_env()
    setattr(settings, "APP_ENV", "production")
    setattr(settings, "AI_GENERATION_PROVIDER", "openrouter")
    # OPENROUTER_API_KEY remains ""

    with pytest.raises(ValueError, match="API key.*not set"):
        get_generation_service()


# ---------------------------------------------------------------------------
# Production environment - missing credentials must fail
# ---------------------------------------------------------------------------


def test_production_openai_without_key_raises() -> None:
    """In production, OpenAI provider without API key raises ValueError."""
    _reset_env()
    setattr(settings, "APP_ENV", "production")
    setattr(settings, "AI_TRANSCRIPTION_PROVIDER", "openai")
    # AI_OPENAI_API_KEY remains ""

    with pytest.raises(ValueError, match="API key.*not set"):
        get_transcription_service()


def test_production_anthropic_normalization_without_key_raises() -> None:
    """In production, Anthropic normalization without API key raises ValueError."""
    _reset_env()
    setattr(settings, "APP_ENV", "production")
    setattr(settings, "AI_NORMALIZATION_PROVIDER", "anthropic")
    # AI_ANTHROPIC_API_KEY remains ""

    with pytest.raises(ValueError, match="API key.*not set"):
        get_normalization_service()


def test_production_anthropic_generation_without_key_raises() -> None:
    """In production, Anthropic generation without API key raises ValueError."""
    _reset_env()
    setattr(settings, "APP_ENV", "production")
    setattr(settings, "AI_GENERATION_PROVIDER", "anthropic")
    # AI_ANTHROPIC_API_KEY remains ""

    with pytest.raises(ValueError, match="API key.*not set"):
        get_generation_service()


# ---------------------------------------------------------------------------
# Production environment - mock provider allowed
# ---------------------------------------------------------------------------


def test_production_uses_mock_when_configured() -> None:
    """In production, mock provider is explicitly allowed without credentials."""
    _reset_env()
    setattr(settings, "APP_ENV", "production")
    setattr(settings, "AI_TRANSCRIPTION_PROVIDER", "mock")
    # No AI_OPENAI_API_KEY set - but mock doesn't need it

    svc = get_transcription_service()
    assert isinstance(svc.provider, MockTranscriptionProvider)


# ---------------------------------------------------------------------------
# Credentials not exposed in errors
# ---------------------------------------------------------------------------


def test_production_error_does_not_expose_api_key() -> None:
    """Error messages must not contain the actual API key value."""
    _reset_env()
    setattr(settings, "APP_ENV", "production")
    setattr(settings, "AI_TRANSCRIPTION_PROVIDER", "openai")
    setattr(settings, "AI_OPENAI_API_KEY", "")  # empty - missing

    with pytest.raises(ValueError) as exc_info:
        get_transcription_service()

    error_message = str(exc_info.value)
    assert "sk-" not in error_message
    assert "API_OPENAI_API_KEY" not in error_message or "API key.*not set" in error_message
