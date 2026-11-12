from __future__ import annotations
from abc import ABC, abstractmethod
from app.services.ai.contracts import EncounterContext, GenerationResult, StructuredDischargeDraft
from app.services.ai.transcription_contracts import ProviderTranscriptionResult


class AudioTranscriptionProvider(ABC):
    """Provider boundary for audio-to-text transcription.

    Implementations must document privacy, retention, and any external API usage.
    """

    @abstractmethod
    def transcribe(
        self,
        audio_bytes: bytes,
        content_type: str,
        language: str | None = None,
    ) -> ProviderTranscriptionResult:
        """Transcribe audio bytes into text with optional timestamps and language.

        Args:
            audio_bytes: Raw audio file bytes.
            content_type: MIME type of the audio (e.g. "audio/wav", "audio/mpeg").
            language: Optional language hint (e.g. "en", "hi", or "en,hi" for
                code-switching). Providers that do not support language hints
                should ignore this parameter and report it in
                ``requested_language`` without applying it.

        Returns:
            ProviderTranscriptionResult with recognized text, segments, language,
            and any provider-specific warnings.
        """
        raise NotImplementedError

class DischargeSummaryProvider(ABC):
    """Provider boundary for structured draft generation."""
    @abstractmethod
    def generate(self, context: EncounterContext) -> GenerationResult:
        raise NotImplementedError

class MockDischargeSummaryProvider(DischargeSummaryProvider):
    """No network calls and no clinical content; safe for wiring/tests."""
    def generate(self, context: EncounterContext) -> GenerationResult:
        draft = StructuredDischargeDraft(
            status="mock",
            global_warnings=[
                "Mock provider only: no clinical summary was generated.",
                "A configured, approved AI provider and clinician review are required.",
            ],
        )
        return GenerationResult(
            provider="mock", model="no-model", draft=draft,
            input_artifact_ids=[item.upload_id for item in context.artifacts],
        )
