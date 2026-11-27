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

This conftest applies safe overrides via pytest's monkeypatch before
every test and restores them afterward, preventing cross-test
contamination. Production security validation is not weakened: the
overrides apply only to the test process and `.env` is never modified.
"""

from app.core.config import settings

import pytest


TEST_OTP_HASH_SALT = "test-salt-value-for-otp-hashing-minimum-thirty-two-chars"


@pytest.fixture(autouse=True)
def _isolated_test_settings(monkeypatch: pytest.MonkeyPatch):
    """Reset all settings to safe test values before each test.

    Overrides are applied via monkeypatch so original values are restored
    after each test, even when a test intentionally mutates settings.
    Production security validation is not weakened: the overrides apply only
    to the test process and `.env` is never modified.
    """
    # Non-AI settings are always isolated.
    monkeypatch.setattr(settings, "APP_ENV", "test")
    monkeypatch.setattr(settings, "OTP_HASH_SALT", TEST_OTP_HASH_SALT)
    monkeypatch.setattr(settings, "SMS_PROVIDER", "test")
    monkeypatch.setattr(settings, "EMAIL_PROVIDER", "test")

    # AI provider overrides for ordinary tests. No real AI provider is used
    # in tests; Google Gemini has been removed from the pipeline.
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

    yield
