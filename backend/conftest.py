"""Centralized test configuration and fixtures.

Ensures all tests run with safe, isolated settings and never contact
real AI providers, SMS providers, or external services unless a test
explicitly opts in.

The shared `settings` singleton (app.core.config.settings) is populated
from `.env` at import time, which can contain production values such as
`AI_ENABLE_REAL_PROVIDERS=true` and real API keys. Without isolation,
those values leak into tests and cause:
- Real provider selection instead of mocks
- Credential-missing errors when real providers are selected but keys
  are not configured for the test scenario
- OTP_HASH_SALT validation failures when APP_ENV leaks as "production"

This conftest sets safe test-only environment values before importing the
cached Settings singleton, so tests never load production .env values.
"""

from __future__ import annotations

import os

# Configure the test process before importing the cached Settings singleton.
# These values are synthetic and are used only by mocked/unit-test operations.
os.environ.update(
    {
        "CLOUDFLARE_R2_ACCOUNT_ID": "r2account123",
        "CLOUDFLARE_R2_ACCESS_KEY_ID": "r2accesstoken123",
        "CLOUDFLARE_R2_SECRET_ACCESS_KEY": "r2secret123",
        "CLOUDFLARE_R2_BUCKET_NAME": "r2bucket123",
        "CLOUDFLARE_R2_ENDPOINT_URL": "https://r2account123.r2.cloudflarestorage.com",
        "CLOUDFLARE_R2_REGION": "us-east-1",
        "APP_ENV": "test",
        "OTP_HASH_SALT": "test-salt-value-for-otp-hashing-minimum-thirty-two-chars",
        "SMS_PROVIDER": "test",
        "EMAIL_PROVIDER": "test",
        # AI provider overrides
        "AI_PROVIDER": "mock",
        "AI_TRANSCRIPTION_PROVIDER": "mock",
        "AI_NORMALIZATION_PROVIDER": "mock",
        "AI_GENERATION_PROVIDER": "mock",
        "AI_VALIDATION_PROVIDER": "mock",
        "AI_ENABLE_REAL_PROVIDERS": "False",
        "AI_ANTHROPIC_API_KEY": "",
        "AI_OPENAI_API_KEY": "",
        "OPENROUTER_API_KEY": "",
        "ANTHROPIC_API_KEY": "",
        "ANTHROPIC_MODEL": "claude-3-5-sonnet-20241022",
    }
)

# Import only after the test environment overrides are in place, so settings
# and modules that cache it never load production .env values.
from app.core.config import settings

from app.services.storage_factory import reset_storage_cache

import pytest


TEST_OTP_HASH_SALT = "test-salt-value-for-otp-hashing-minimum-thirty-two-chars"

# Environment-variable overrides for R2 (these do not modify .env).
_R2_ENV_VARS = {
    "CLOUDFLARE_R2_ACCOUNT_ID": "r2account123",
    "CLOUDFLARE_R2_ACCESS_KEY_ID": "r2accesstoken123",
    "CLOUDFLARE_R2_SECRET_ACCESS_KEY": "r2secret123",
    "CLOUDFLARE_R2_BUCKET_NAME": "r2bucket123",
    "CLOUDFLARE_R2_ENDPOINT_URL": "https://r2account123.r2.cloudflarestorage.com",
    "CLOUDFLARE_R2_REGION": "us-east-1",
}

# Environment-variable overrides for AI (these do not modify .env).
_AI_ENV_VARS = {
    "AI_PROVIDER": "mock",
    "AI_TRANSCRIPTION_PROVIDER": "mock",
    "AI_NORMALIZATION_PROVIDER": "mock",
    "AI_GENERATION_PROVIDER": "mock",
    "AI_VALIDATION_PROVIDER": "mock",
    "AI_ENABLE_REAL_PROVIDERS": "False",
    "AI_ANTHROPIC_API_KEY": "",
    "AI_OPENAI_API_KEY": "",
    "OPENROUTER_API_KEY": "",
    "ANTHROPIC_API_KEY": "",
    "ANTHROPIC_MODEL": "claude-3-5-sonnet-20241022",
}


@pytest.fixture(autouse=True)
def _isolated_test_settings(monkeypatch: pytest.MonkeyPatch):
    """Reset all settings to safe test values before each test.

    Overrides are applied via environment variables and settings attributes
    so original values are restored after each test, even when a test
    intentionally mutates settings.
    Production security validation is not weakened: the overrides apply
    only to the test process and `.env` is never modified.
    """
    # Keep environment-based settings isolated for code that reads os.environ.
    for key, value in _R2_ENV_VARS.items():
        monkeypatch.setenv(key, value)

    # Apply AI environment-variable overrides (takes precedence over .env)
    for key, value in _AI_ENV_VARS.items():
        monkeypatch.setenv(key, value)

    # Non-AI settings are always isolated via environment variables.
    monkeypatch.setenv("APP_ENV", "test")
    monkeypatch.setenv("OTP_HASH_SALT", TEST_OTP_HASH_SALT)
    monkeypatch.setenv("SMS_PROVIDER", "test")
    monkeypatch.setenv("EMAIL_PROVIDER", "test")

    # The Settings object is cached at import time. Set R2 attributes through
    # its public model interface for the duration of each test as well.
    for key, value in _R2_ENV_VARS.items():
        monkeypatch.setattr(settings, key, value)
    # AI provider overrides for ordinary tests. No real AI provider is used
    # in tests; Google Gemini has been removed from the pipeline.
    # Monkeypatch is still used for backward compatibility.
    monkeypatch.setattr(settings, "AI_PROVIDER", "mock")
    monkeypatch.setattr(settings, "AI_TRANSCRIPTION_PROVIDER", "mock")
    monkeypatch.setattr(settings, "AI_NORMALIZATION_PROVIDER", "mock")
    monkeypatch.setattr(settings, "AI_GENERATION_PROVIDER", "mock")
    monkeypatch.setattr(settings, "AI_VALIDATION_PROVIDER", "mock")
    monkeypatch.setattr(settings, "AI_ENABLE_REAL_PROVIDERS", False)
    monkeypatch.setattr(settings, "AI_ANTHROPIC_API_KEY", "")
    monkeypatch.setattr(settings, "AI_OPENAI_API_KEY", "")
    monkeypatch.setattr(settings, "OPENROUTER_API_KEY", "")
    monkeypatch.setattr(settings, "ANTHROPIC_API_KEY", "")
    monkeypatch.setattr(settings, "ANTHROPIC_MODEL", "claude-3-5-sonnet-20241022")

    # Database URL for tests
    monkeypatch.setattr(settings, "DATABASE_URL", "postgresql://test:test@localhost/test")

    # Reset cached storage instances so each test gets a fresh initialization
    # respecting the overridden settings above.
    reset_storage_cache()

    yield

    # monkeypatch restores prior per-process values at fixture teardown.
