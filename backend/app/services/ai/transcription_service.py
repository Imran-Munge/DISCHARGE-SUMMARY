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
    ) -> TranscriptionResult:
        """Transcribe audio bytes into text with metadata.

        Args:
            upload_id: The UploadObject ID this audio belongs to.
            filename: Original filename of the upload.
            content_type: MIME type of the audio.
            body: Raw audio bytes.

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
            )

        # Delegate to provider
        try:
            provider_result = self._provider.transcribe(audio_bytes=body, content_type=normalized)
        except TimeoutError as exc:
            return TranscriptionResult(
                upload_id=upload_id,
                filename=filename,
                content_type=content_type,
                status="timeout",
                provider=self._provider_name(),
                errors=[f"Transcription timeout: {exc}"],
            )
        except Exception as exc:
            return TranscriptionResult(
                upload_id=upload_id,
                filename=filename,
                content_type=content_type,
                status="error",
                provider=self._provider_name(),
                errors=[f"Transcription provider failed: {exc}"],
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
            )

        # Build final result
        text = provider_result.text or ""
        status: Literal["success", "empty"] = "empty" if not text.strip() else "success"

        return TranscriptionResult(
            upload_id=upload_id,
            filename=filename,
            content_type=content_type,
            status=status,
            text=text,
            language=provider_result.language,
            segments=[
                TranscriptionSegment(
                    start_time=seg.start_time,
                    end_time=seg.end_time,
                    text=seg.text,
                    confidence=seg.confidence,
                )
                for seg in provider_result.segments
            ],
            duration_seconds=provider_result.duration_seconds,
            confidence=provider_result.confidence,
            provider=provider_result.provider,
            model=provider_result.model,
            warnings=list(provider_result.warnings),
            errors=[],
        )

    def _provider_name(self) -> str:
        return getattr(self._provider, "__class__", type(self._provider)).__name__
