from __future__ import annotations

from abc import ABC, abstractmethod
from typing import Literal, Optional
from uuid import UUID

from app.core.config import settings
from app.services.ai.providers import AudioTranscriptionProvider
from app.services.ai.transcription_contracts import (
    ProviderTranscriptionResult,
    TranscriptionResult,
    TranscriptionSegment,
)
from app.services.upload_validation import AUDIO_CONTENT_TYPES


class TranscriptionServiceInterface(ABC):
    """Abstract interface for audio transcription orchestration.

    Implementations handle validation, provider invocation, and result
    wrapping. Keep independent of discharge-summary generation.
    """

    @abstractmethod
    def transcribe(
        self,
        *,
        upload_id: UUID,
        filename: str,
        content_type: str,
        body: bytes,
        language: str | None = None,
    ) -> TranscriptionResult:
        """Transcribe audio bytes into text with metadata.

        Args:
            upload_id: The UploadObject ID this audio belongs to.
            filename: Original filename of the upload.
            content_type: MIME type of the audio.
            body: Raw audio bytes.
            language: Optional language hint (Tesseract/OpenAI Whisper code,
                e.g. "en", "hi", or "en,hi" for code-switching). Not all
                providers support language hints; unsupported hints are
                reported in warnings rather than silently ignored.

        Returns:
            TranscriptionResult with text, segments, language, and status.
        """
        raise NotImplementedError


class TranscriptionService(TranscriptionServiceInterface):
    """Orchestrates audio transcription through a configured provider.

    Validates format and size, delegates to the provider, and wraps the
    result with upload metadata. Independent of discharge-summary generation.
    """

    MAX_AUDIO_BYTES = settings.UPLOAD_MAX_BYTES
    MAX_AUDIO_DURATION_SECONDS = 3600  # 1 hour maximum

    def __init__(self, provider: AudioTranscriptionProvider) -> None:
        self._provider = provider

    @property
    def provider(self) -> AudioTranscriptionProvider:
        """Expose the configured adapter for diagnostics without exposing credentials."""
        return self._provider

    def transcribe(
        self,
        *,
        upload_id: UUID,
        filename: str,
        content_type: str,
        body: bytes,
        language: str | None = None,
    ) -> TranscriptionResult:
        normalized = (content_type or "").lower().strip()

        # Format validation
        if normalized not in AUDIO_CONTENT_TYPES:
            return TranscriptionResult(
                upload_id=upload_id,
                filename=filename,
                content_type=content_type,
                status="unsupported",
                provider=self._provider_name(),
                errors=[f"Unsupported audio content type: {content_type}"],
                requested_language=language,
            )

        # Empty audio
        if not body:
            return TranscriptionResult(
                upload_id=upload_id,
                filename=filename,
                content_type=content_type,
                status="empty",
                provider=self._provider_name(),
                errors=["Audio file is empty"],
                requested_language=language,
            )

        # Size limit
        if len(body) > self.MAX_AUDIO_BYTES:
            return TranscriptionResult(
                upload_id=upload_id,
                filename=filename,
                content_type=content_type,
                status="error",
                provider=self._provider_name(),
                errors=[
                    f"Audio file exceeds maximum size of {self.MAX_AUDIO_BYTES} bytes"
                ],
                requested_language=language,
            )

        # Validate language hint against allowed languages
        warnings: list[str] = []
        if language:
            allowed = [l.strip() for l in settings.TRANSCRIPTION_ALLOWED_LANGUAGES.split(",") if l.strip()]
            requested_langs = [l.strip() for l in language.split(",") if l.strip()]
            unsupported = [l for l in requested_langs if l not in allowed]
            if unsupported:
                warnings.append(
                    f"Transcription language(s) {','.join(unsupported)} not in allowed list "
                    f"({settings.TRANSCRIPTION_ALLOWED_LANGUAGES}). Proceeding without language hint."
                )
                language = None

        # Delegate to provider
        try:
            try:
                provider_result = self._provider.transcribe(
                    audio_bytes=body, content_type=normalized, language=language
                )
            except TypeError as exc:
                if "language" in str(exc):
                    # Provider doesn't accept language parameter; retry without it
                    provider_result = self._provider.transcribe(
                        audio_bytes=body, content_type=normalized
                    )
                else:
                    raise
        except TimeoutError as exc:
            return TranscriptionResult(
                upload_id=upload_id,
                filename=filename,
                content_type=content_type,
                status="timeout",
                provider=self._provider_name(),
                errors=[f"Transcription timeout: {exc}"],
                requested_language=language,
            )
        except Exception as exc:
            return TranscriptionResult(
                upload_id=upload_id,
                filename=filename,
                content_type=content_type,
                status="error",
                provider=self._provider_name(),
                errors=[f"Transcription provider failed: {exc}"],
                requested_language=language,
            )

        # Validate provider result
        if not isinstance(provider_result, ProviderTranscriptionResult):
            return TranscriptionResult(
                upload_id=upload_id,
                filename=filename,
                content_type=content_type,
                status="error",
                provider=self._provider_name(),
                errors=["Transcription provider returned an invalid response"],
                requested_language=language,
            )

        # Build final result
        text = provider_result.text or ""
        status: Literal["success", "empty"] = "empty" if not text.strip() else "success"

        # Collect uncertain terms from segments
        uncertain_terms: list[str] = []
        for seg in provider_result.segments:
            if seg.uncertain and seg.uncertainty_reason:
                uncertain_terms.append(f"{seg.text} ({seg.uncertainty_reason})")

        return TranscriptionResult(
            upload_id=upload_id,
            filename=filename,
            content_type=content_type,
            status=status,
            text=text,
            language=provider_result.language,
            requested_language=provider_result.requested_language or language,
            provider_language=provider_result.provider_language,
            segments=[
                TranscriptionSegment(
                    start_time=seg.start_time,
                    end_time=seg.end_time,
                    text=seg.text,
                    confidence=seg.confidence,
                    language=seg.language,
                    uncertain=seg.uncertain,
                    uncertainty_reason=seg.uncertainty_reason,
                )
                for seg in provider_result.segments
            ],
            duration_seconds=provider_result.duration_seconds,
            confidence=provider_result.confidence,
            provider=provider_result.provider,
            model=provider_result.model,
            warnings=list(provider_result.warnings) + warnings,
            errors=[],
            uncertain_terms=uncertain_terms,
        )

    def _provider_name(self) -> str:
        return getattr(self._provider, "__class__", type(self._provider)).__name__
