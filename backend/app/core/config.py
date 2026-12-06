import logging
from pathlib import Path
from typing import Literal, Self

from pydantic import ModelWrapValidatorHandler, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

logger = logging.getLogger(__name__)
BACKEND_ENV_FILE = Path(__file__).resolve().parents[2] / ".env"


# Known OpenRouter model identifiers. AI_MODEL is validated against this
# list when real providers are enabled; an unrecognized model is replaced
# with DEFAULT_OPENROUTER_MODEL at startup instead of failing mid-request.
KNOWN_OPENROUTER_MODEL_IDS: frozenset[str] = frozenset({
    # Anthropic Claude family
    "anthropic/claude-3-haiku",
    "anthropic/claude-3-sonnet",
    "anthropic/claude-3-opus",
    "anthropic/claude-3.5-sonnet",
    "anthropic/claude-3.5-haiku",
    "anthropic/claude-haiku-5.5",
    "anthropic/claude-sonnet-4-20250514",
    "anthropic/claude-opus-4-20250514",
    "anthropic/claude-opus-4-1",
    # OpenAI family
    "openai/gpt-4o",
    "openai/gpt-4o-mini",
    "openai/gpt-4-turbo",
    # Meta Llama family
    "meta-llama/llama-3.1-405b-instruct",
    "meta-llama/llama-3.1-70b-instruct",
    "meta-llama/llama-3.1-8b-instruct",
    "meta-llama/llama-3.2-3b-instruct",
    "meta-llama/llama-3.2-11b-instruct",
    # Google Gemini family
    "google/gemini-2.0-flash-001",
    "google/gemini-2.0-flash-lite-001",
    # DeepSeek family
    "deepseek/deepseek-chat",
    "deepseek/deepseek-coder",
    # Mistral family
    "mistralai/mistral-7b-instruct",
    "mistralai/mixtral-8x7b-instruct",
})

# Default model substituted when AI_MODEL is not a known OpenRouter ID.
DEFAULT_OPENROUTER_MODEL = "anthropic/claude-3-haiku"


class Settings(BaseSettings):
    DATABASE_URL: str = "postgresql://test:test@localhost/test"
    APP_ENV: str = "development"

    # Database connection pool settings
    # These are calculated for the deployment architecture:
    # - Main API process: 1 process with pool_size connections
    # - Scan worker process: 1 separate process with its own pool (via UPLOAD_SCAN_DATABASE_URL)
    # - Potential AI pipeline workers: N processes (if deployed separately)
    # Total connections = (main_pool + scan_worker_pool + N * worker_pool) ≤ provider limit
    # Default provider limit for managed PostgreSQL (e.g., Supabase, Neon, RDS) is often 100-500.
    # Conservative defaults for a single API + scan worker deployment:
    DATABASE_POOL_SIZE: int = 10
    DATABASE_MAX_OVERFLOW: int = 5
    DATABASE_POOL_TIMEOUT: int = 30
    DATABASE_POOL_RECYCLE: int = 300

    GOOGLE_CLIENT_IDS: str = ""
    APPLE_CLIENT_IDS: str = ""
    APPLE_WEB_CLIENT_ID: str = ""
    APPLE_REDIRECT_URI: str = ""
    APPLE_TEAM_ID: str = ""
    APPLE_KEY_ID: str = ""
    APPLE_PRIVATE_KEY_PATH: str = ""
    PLATFORM_ADMIN_EMAIL: str = "blackmintlabs@gmail.com"

    AUTH_COOKIE_NAME: str = "discharge_session"
    AUTH_SESSION_TTL_SECONDS: int = 2592000
    AUTH_COOKIE_SECURE: bool = False
    AUTH_COOKIE_SAMESITE: Literal["lax", "strict", "none"] = "lax"
    FRONTEND_ORIGINS: str = "http://localhost:3000"

    SMS_PROVIDER: Literal["aws_sns", "test"] = "test"
    SMS_REGION: str = "ap-south-1"
    SMS_SENDER_ID: str = ""
    SMS_TRANSACTIONAL_TYPE: str = "Transactional"
    OTP_HASH_SALT: str = ""
    OTP_DEFAULT_REGION: str = "IN"
    OTP_TTL_SECONDS: int = 300
    OTP_RESEND_COOLDOWN_SECONDS: int = 60
    OTP_MAX_ATTEMPTS: int = 5
    OTP_PHONE_SEND_LIMIT: int = 5
    OTP_PHONE_SEND_WINDOW_SECONDS: int = 3600
    OTP_IP_SEND_LIMIT: int = 10
    OTP_IP_SEND_WINDOW_SECONDS: int = 3600
    PASSWORD_RESET_TOKEN_TTL_SECONDS: int = 3600
    EMAIL_PROVIDER: Literal["resend", "ses", "test"] = "test"
    EMAIL_FROM: str = ""
    RESEND_API_KEY: str = ""
    INVITATION_PIN_TTL_SECONDS: int = 600
    INVITATION_PIN_MAX_ATTEMPTS: int = 5
    PASSWORD_RESET_BASE_URL: str = "http://localhost:3000/reset-password"
    PASSWORD_LOGIN_USER_LIMIT: int = 10
    PASSWORD_LOGIN_USER_WINDOW_SECONDS: int = 900
    PASSWORD_LOGIN_IP_LIMIT: int = 30
    PASSWORD_LOGIN_IP_WINDOW_SECONDS: int = 900

    UPLOAD_BUCKET: str = ""
    UPLOAD_REGION: str = "ap-south-1"
    UPLOAD_KMS_KEY_ID: str = ""
    UPLOAD_MAX_BYTES: int = 20 * 1024 * 1024
    UPLOAD_URL_TTL_SECONDS: int = 300

    MALWARE_SCANNER_HOST: str = ""
    MALWARE_SCANNING_ENABLED: bool = True
    MALWARE_SCANNER_PORT: int = 3310
    MALWARE_SCANNER_TIMEOUT_SECONDS: int = 90
    MALWARE_SCAN_WORKER_POLL_SECONDS: float = 2.0
    MALWARE_SCAN_BATCH_SIZE: int = 50
    MALWARE_SCAN_LEASE_SECONDS: int = 600
    MALWARE_SCAN_MAX_ATTEMPTS: int = 8
    MALWARE_SCAN_RETRY_BASE_SECONDS: int = 15
    MALWARE_SCAN_RETRY_MAX_SECONDS: int = 1800
    UPLOAD_SCAN_DATABASE_URL: str = ""
    SUPABASE_PROJECT_ID: str = ""

    # PostgreSQL-backed patient batch queue. The API starts an embedded consumer
    # by default; a dedicated worker process can run alongside it safely.
    BATCH_PROCESSING_WORKER_ENABLED: bool = True
    BATCH_PROCESSING_WORKER_POLL_SECONDS: float = 0.5
    BATCH_PROCESSING_MAX_CONCURRENCY: int = 5
    BATCH_PROCESSING_LEASE_SECONDS: int = 600
    BATCH_PROCESSING_MAX_ATTEMPTS: int = 4
    BATCH_PROCESSING_RETRY_BASE_SECONDS: int = 15
    BATCH_PROCESSING_RETRY_MAX_SECONDS: int = 900

    # Cloudflare R2 (S3-compatible) storage configuration
    CLOUDFLARE_R2_ACCOUNT_ID: str = ""
    CLOUDFLARE_R2_ACCESS_KEY_ID: str = ""
    CLOUDFLARE_R2_SECRET_ACCESS_KEY: str = ""
    CLOUDFLARE_R2_BUCKET_NAME: str = ""
    CLOUDFLARE_R2_ENDPOINT_URL: str = ""
    CLOUDFLARE_R2_REGION: str = "us-east-1"

    # AI provider configuration
    AI_PROVIDER: str = "mock"
    AI_TRANSCRIPTION_PROVIDER: str = "mock"
    AI_NORMALIZATION_PROVIDER: str = "mock"
    AI_GENERATION_PROVIDER: str = "mock"
    AI_VALIDATION_PROVIDER: str = "mock"

    # Centralized model selection. Change this single value to switch models
    # (e.g. to a Claude Sonnet 5.5 model on OpenRouter) without rewriting
    # the pipeline.
    AI_MODEL: str = "anthropic/claude-haiku-5.5"

    # Direct Anthropic API configuration (for document extraction)
    # Uses official Anthropic SDK with document/image input
    ANTHROPIC_API_KEY: str = ""
    ANTHROPIC_MODEL: str = "claude-3-5-sonnet-20241022"  # Sonnet 3.5 for extraction

    AI_ANTHROPIC_API_KEY: str = ""
    AI_OPENAI_API_KEY: str = ""
    OPENROUTER_API_KEY: str = ""
    OPENROUTER_BASE_URL: str = "https://openrouter.ai/api/v1"

    # Groq provider configuration
    GROQ_API_KEY: str = ""
    GROQ_BASE_URL: str = "https://api.groq.com/openai/v1"
    GROQ_TRANSCRIPTION_MODEL: str = "whisper-large-v3"
    GROQ_NORMALIZATION_MODEL: str = "qwen/qwen3.8-27b"
    GROQ_GENERATION_MODEL: str = "openai/gpt-oss-120b"

    # Cerebras provider configuration
    CEREBRAS_API_KEY: str = ""
    CEREBRAS_BASE_URL: str = "https://api.cerebras.ai/v1"
    CEREBRAS_NORMALIZATION_MODEL: str = "qwen-3.8-27b"
    CEREBRAS_GENERATION_MODEL: str = "gpt-oss-120b"

    AI_REQUEST_TIMEOUT_SECONDS: int = 30
    AI_MAX_RETRIES: int = 3
    AI_ENABLE_REAL_PROVIDERS: bool = False
    AI_FREE_ONLY: bool = True
    AI_ALLOW_PAID_PROVIDER_FALLBACK: bool = False

    # Total wall-clock budget for a single provider call (all retries
    # included). Prevents nested retry compounding from hanging the
    # frontend for minutes on a bad model or key.
    AI_PROVIDER_TOTAL_TIMEOUT_SECONDS: int = 120

    # PDF extraction safety limits
    MAX_PDF_PAGES_PER_DOCUMENT: int = 200
    MAX_PDF_EXTRACTION_SECONDS: int = 120

    # DOCX ZIP archive safety limits (defense in depth alongside upload_validation.py)
    DOCX_MAX_ZIP_ENTRIES: int = 1000
    DOCX_MAX_UNCOMPRESSED_BYTES: int = 50 * 1024 * 1024
    DOCX_MAX_ENTRY_BYTES: int = 10 * 1024 * 1024
    DOCX_MAX_COMPRESSION_RATIO: float = 50.0

    # Extraction retry configuration (transient failures only)
    EXTRACTION_MAX_RETRIES: int = 3
    EXTRACTION_RETRY_BASE_SECONDS: float = 1.0
    EXTRACTION_RETRY_MAX_SECONDS: float = 30.0
    EXTRACTION_RETRY_JITTER_SECONDS: float = 0.5

    # Per-OCR-page timeout (seconds) for OCR recognition + page rendering
    OCR_PAGE_TIMEOUT_SECONDS: int = 30

    # PDF page rendering timeout (seconds) for pdf2image subprocess
    PDF_RENDER_TIMEOUT_SECONDS: int = 30

    # Storage read retry configuration (transient failures only)
    STORAGE_READ_MAX_RETRIES: int = 2
    STORAGE_READ_BASE_SECONDS: float = 0.5
    STORAGE_READ_MAX_SECONDS: float = 10.0

    # OCR image preprocessing configuration
    OCR_PREPROCESSING_ENABLED: bool = True
    OCR_PREPROCESS_GRAYSCALE: bool = True
    OCR_PREPROCESS_CONTRAST: bool = True
    OCR_PREPROCESS_NOISE_REDUCTION: bool = True
    OCR_PREPROCESS_DESKEW: bool = True
    OCR_PREPROCESS_THRESHOLD: bool = True
    OCR_PREPROCESS_MAX_SKEW_ANGLE: float = 5.0
    OCR_PREPROCESS_SKEW_STEP: float = 0.5
    OCR_PREPROCESS_CONTRAST_CUTOFF: float = 1.0
    OCR_PREPROCESS_NOISE_FILTER_SIZE: int = 3

    # Resolution normalization: upscale small images so small medical text
    # is legible to Tesseract. Only applied when the image width or height
    # falls below the minimum dimension.
    OCR_PREPROCESS_RESOLUTION_NORMALIZATION: bool = True
    OCR_PREPROCESS_MIN_WIDTH: int = 1600
    OCR_PREPROCESS_MIN_HEIGHT: int = 1200

    # Large image safety cap: downscale images whose longest side exceeds
    # this limit to avoid excessive memory/CPU use during OCR.
    OCR_PREPROCESS_MAX_DIMENSION: int = 2000

    # Shadow / uneven illumination removal: normalizes lighting across the
    # page so that shadows (e.g. from phone photographs) do not obscure text.
    OCR_PREPROCESS_SHADOW_REMOVAL: bool = True
    OCR_PREPROCESS_SHADOW_BLUR_RADIUS: int = 35

    # Automatic orientation detection using Tesseract OSD. Applied when
    # EXIF orientation and deskew do not resolve a rotated document.
    OCR_PREPROCESS_OSD_ORIENTATION: bool = True

    # OCR language configuration (Tesseract language codes, comma-separated)
    # Default: English only. Add "hin" for Hindi when tesseract-ocr-hin is installed.
    OCR_LANGUAGES: str = "eng"
    OCR_LANGUAGE_FALLBACK: str = "eng"

    # Transcription language configuration
    TRANSCRIPTION_LANGUAGE: str = "en"
    TRANSCRIPTION_ALLOWED_LANGUAGES: str = "en,hi"

    @model_validator(mode="after")
    def _require_malware_scanning_in_production(self: Self) -> Self:
        if self.APP_ENV.lower() == "production" and not self.MALWARE_SCANNING_ENABLED:
            raise ValueError("MALWARE_SCANNING_ENABLED must be true in production")
        return self

    @model_validator(mode="after")
    def _validate_batch_processing_settings(self: Self) -> Self:
        positive = (
            self.BATCH_PROCESSING_WORKER_POLL_SECONDS,
            self.BATCH_PROCESSING_MAX_CONCURRENCY,
            self.BATCH_PROCESSING_LEASE_SECONDS,
            self.BATCH_PROCESSING_MAX_ATTEMPTS,
            self.BATCH_PROCESSING_RETRY_BASE_SECONDS,
            self.BATCH_PROCESSING_RETRY_MAX_SECONDS,
        )
        if any(value <= 0 for value in positive):
            raise ValueError("Batch processing worker settings must be positive")
        if self.BATCH_PROCESSING_MAX_CONCURRENCY > 5:
            raise ValueError("Batch processing concurrency cannot exceed the five-patient batch limit")
        if self.BATCH_PROCESSING_MAX_ATTEMPTS > 10:
            raise ValueError("Batch processing attempts cannot exceed 10")
        if self.BATCH_PROCESSING_RETRY_MAX_SECONDS < self.BATCH_PROCESSING_RETRY_BASE_SECONDS:
            raise ValueError("Batch processing maximum retry delay must be at least the base delay")
        return self

    @model_validator(mode="after")
    def _validate_password_login_throttling(self: Self) -> Self:
        limits = (
            self.PASSWORD_LOGIN_USER_LIMIT,
            self.PASSWORD_LOGIN_USER_WINDOW_SECONDS,
            self.PASSWORD_LOGIN_IP_LIMIT,
            self.PASSWORD_LOGIN_IP_WINDOW_SECONDS,
        )
        if any(value <= 0 for value in limits):
            raise ValueError("Password login throttle limits and windows must be positive")
        return self

    @model_validator(mode="after")
    def _validate_ai_provider_credentials(self: Self) -> Self:
        """Validate AI provider credentials in production.

        In production, if a real AI provider is configured but its API key
        is missing, raise a clear configuration error instead of silently
        falling back to mock providers. In development and test, mock
        fallback is permitted unless AI_ENABLE_REAL_PROVIDERS is True.
        """
        enable_real = self.AI_ENABLE_REAL_PROVIDERS
        if self.APP_ENV.lower() != "production" and not enable_real:
            return self

        # Map provider names to their required API key fields.
        provider_api_key_fields: dict[str, str] = {
            "openai": "AI_OPENAI_API_KEY",
            "anthropic": "AI_ANTHROPIC_API_KEY",
            "openrouter": "OPENROUTER_API_KEY",
            "groq": "GROQ_API_KEY",
            "cerebras": "CEREBRAS_API_KEY",
        }

        # Map provider setting fields to their value for checking.
        provider_fields: list[str] = [
            "AI_TRANSCRIPTION_PROVIDER",
            "AI_NORMALIZATION_PROVIDER",
            "AI_GENERATION_PROVIDER",
        ]

        missing: list[str] = []
        for provider_field in provider_fields:
            provider_name = getattr(self, provider_field) or "mock"
            if provider_name == "mock":
                continue
            key_field = provider_api_key_fields.get(provider_name)
            if key_field is None:
                missing.append(f"{provider_field}={provider_name} but no API key field mapped")
                continue
            api_key = getattr(self, key_field)
            if not api_key:
                missing.append(f"{provider_field}={provider_name} but {key_field} is not set")

        if missing:
            raise ValueError(
                "AI provider credentials missing: " + "; ".join(missing)
            )

        return self

    @model_validator(mode="after")
    def _validate_ai_model(self: Self) -> Self:
        """Validate AI_MODEL against known OpenRouter model IDs.

        Real provider calls fail mid-request with an obscure provider error
        when the model ID is unknown. Catch the misconfiguration at startup
        instead: when real providers are enabled and AI_MODEL is not a known
        OpenRouter identifier, substitute the validated default so the
        pipeline starts with a working model rather than failing later.
        """
        if self.APP_ENV.lower() != "production" and not self.AI_ENABLE_REAL_PROVIDERS:
            return self

        model = (self.AI_MODEL or "").strip()
        if model and model not in KNOWN_OPENROUTER_MODEL_IDS:
            logger.warning(
                "AI_MODEL=%r is not a known OpenRouter model ID; substituting "
                "default model %s at startup to avoid mid-request provider failures.",
                model,
                DEFAULT_OPENROUTER_MODEL,
            )
            object.__setattr__(
                self,
                "AI_MODEL",
                DEFAULT_OPENROUTER_MODEL,
            )

        return self

    model_config = SettingsConfigDict(
        env_file=BACKEND_ENV_FILE,
        env_file_encoding="utf-8",
        extra="ignore",
    )

    @staticmethod
    def _csv_values(value: str) -> tuple[str, ...]:
        return tuple(item.strip() for item in value.split(",") if item.strip())

    @property
    def google_client_ids(self) -> tuple[str, ...]:
        return self._csv_values(self.GOOGLE_CLIENT_IDS)

    @property
    def apple_client_ids(self) -> tuple[str, ...]:
        return self._csv_values(self.APPLE_CLIENT_IDS)

    @property
    def frontend_origins(self) -> tuple[str, ...]:
        origins = list(self._csv_values(self.FRONTEND_ORIGINS))
        # Local development commonly switches between localhost and 127.0.0.1.
        # Treat both loopback names as trusted only outside production.
        if self.APP_ENV.lower() in {"development", "test"}:
            for origin in ("http://localhost:3000", "http://127.0.0.1:3000"):
                if origin not in origins:
                    origins.append(origin)
        return tuple(origins)



settings = Settings()
