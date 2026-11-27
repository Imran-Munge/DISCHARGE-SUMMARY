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

from __future__ import annotations

from app.core.config import settings
from app.services.storage_factory import reset_storage_cache

import pytest


TEST_OTP_HASH_SALT = "test-salt-value-for-otp-hashing-minimum-thirty-two-chars"


# R2 placeholder indicators that is_r2_configured() checks against.
_R2_PLACEHOLDER_INDICATORS = ("your_", "placeholder", "test-", "example", "dummy", "fake")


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

    # --- Cloudinary / R2 test isolation ---

    # Set R2 credentials to placeholder values so is_r2_configured()
    # returns False, directing the storage factory to use Cloudinary.
    monkeypatch.setattr(settings, "CLOUDFLARE_R2_ACCOUNT_ID", "your_account_id")
    monkeypatch.setattr(settings, "CLOUDFLARE_R2_ACCESS_KEY_ID", "your_access_key")
    monkeypatch.setattr(settings, "CLOUDFLARE_R2_SECRET_ACCESS_KEY", "your_secret_key")
    monkeypatch.setattr(settings, "CLOUDFLARE_R2_BUCKET_NAME", "discharge-summary-storage")

    # Set Cloudinary dummy credentials so CloudinaryPatientPhotoStorage()
    # and CloudinaryUploadStorage() initialise successfully without real
    # API access. Tests that need real Cloudinary behaviour patch
    # cloudinary.config; these dummy values are harmless when patched.
    monkeypatch.setattr(settings, "CLOUDINARY_CLOUD_NAME", "test-cloud")
    monkeypatch.setattr(settings, "CLOUDINARY_API_KEY", "test-api-key")
    monkeypatch.setattr(settings, "CLOUDINARY_API_SECRET", "test-api-secret")

    # Reset cached storage instances so each test gets a fresh initialization
    # respecting the monkeypatched settings above.
    reset_storage_cache()

    yield
