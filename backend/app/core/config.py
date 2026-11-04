from typing import Literal

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    DATABASE_URL: str
    APP_ENV: str = "development"

    GOOGLE_CLIENT_IDS: str = ""
    APPLE_CLIENT_IDS: str = ""
    APPLE_WEB_CLIENT_ID: str = ""
    APPLE_REDIRECT_URI: str = ""
    APPLE_TEAM_ID: str = ""
    APPLE_KEY_ID: str = ""
    APPLE_PRIVATE_KEY_PATH: str = ""
    PLATFORM_ADMIN_IDENTITIES: str = ""
    PLATFORM_ADMIN_BOOTSTRAP_TOKEN: str = ""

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
    EMAIL_PROVIDER: Literal["ses", "test"] = "test"
    EMAIL_FROM: str = ""
    PASSWORD_RESET_BASE_URL: str = "http://localhost:3000/reset-password"

    UPLOAD_BUCKET: str = ""
    UPLOAD_REGION: str = "ap-south-1"
    UPLOAD_KMS_KEY_ID: str = ""
    UPLOAD_MAX_BYTES: int = 20 * 1024 * 1024
    UPLOAD_URL_TTL_SECONDS: int = 300

    model_config = SettingsConfigDict(
        env_file=".env",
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
        return self._csv_values(self.FRONTEND_ORIGINS)

    @property
    def platform_admin_identities(self) -> frozenset[tuple[str, str]]:
        identities: set[tuple[str, str]] = set()
        for entry in self._csv_values(self.PLATFORM_ADMIN_IDENTITIES):
            provider, separator, subject = entry.partition(":")
            if separator and provider in {"google", "apple"} and subject:
                identities.add((provider, subject))
        return frozenset(identities)


settings = Settings()
