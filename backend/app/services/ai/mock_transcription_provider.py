from __future__ import annotations

from app.services.ai.providers import AudioTranscriptionProvider
from app.services.ai.transcription_contracts import (
    ProviderTranscriptionResult,
    TranscriptionSegment,
)


class MockTranscriptionProvider(AudioTranscriptionProvider):
    """Deterministic mock transcription provider for testing and wiring.

    Makes no network calls, transcribes no real audio content, and is safe
    for use in tests and local development without external API credentials.
    """

    def __init__(self, transcript_text: str = "Mock transcription of the audio recording.") -> None:
        self._transcript_text = transcript_text
        self.call_count = 0
        self.last_content_type: str | None = None
        self.last_audio_size: int | None = None
        self.last_language: str | None = None

    def transcribe(self, audio_bytes: bytes, content_type: str, language: str | None = None) -> ProviderTranscriptionResult:
        self.call_count += 1
        self.last_content_type = content_type
        self.last_audio_size = len(audio_bytes)
        self.last_language = language

        # Deterministic segments based on transcript length
        text = self._transcript_text
        words = text.split()
        segment_duration = 3.0  # seconds per segment
        segments = []
        current_time = 0.0
        words_per_segment = max(1, len(words) // 3 or 1)
        for i in range(0, len(words), words_per_segment):
            segment_words = words[i : i + words_per_segment]
            segments.append(
                TranscriptionSegment(
                    start_time=round(current_time, 2),
                    end_time=round(current_time + segment_duration, 2),
                    text=" ".join(segment_words),
                    confidence=95.0,
                )
            )
            current_time += segment_duration

        return ProviderTranscriptionResult(
            text=text,
            language="en",
            requested_language=language,
            provider_language="en",
            segments=segments,
            duration_seconds=round(segment_duration * len(segments), 2),
            confidence=95.0,
            warnings=[
                "Mock provider only: no real transcription was performed.",
                "A configured, approved transcription provider is required for production use.",
            ],
            provider="mock",
            model="mock-transcription-v1",
        )
