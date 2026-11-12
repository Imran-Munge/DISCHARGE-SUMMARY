"""Unit tests for audio transcription service and mock provider."""

from __future__ import annotations

import io
import unittest
from unittest.mock import MagicMock
from uuid import uuid4

from app.services.ai.mock_transcription_provider import MockTranscriptionProvider
from app.services.ai.providers import AudioTranscriptionProvider
from app.services.ai.transcription_contracts import (
    ProviderTranscriptionResult,
    TranscriptionResult,
    TranscriptionSegment,
)
from app.services.ai.transcription_service import TranscriptionService
from app.core.config import settings

UPLOAD_ID = uuid4()


def make_wav_bytes() -> bytes:
    """Create minimal valid WAV file bytes (RIFF header + WAVE)."""
    return b"RIFF" + b"\x00\x00\x00\x00" + b"WAVE"


def make_mp3_bytes() -> bytes:
    """Create minimal MP3-like bytes (ID3 header)."""
    return b"ID3" + b"\x00\x00\x00\x00\x00\x00" + b"\x00" * 100


class TestMockTranscriptionProvider(unittest.TestCase):
    """Tests for the MockTranscriptionProvider."""

    def setUp(self):
        self.provider = MockTranscriptionProvider()

    def test_successful_transcription(self):
        result = self.provider.transcribe(audio_bytes=make_wav_bytes(), content_type="audio/wav")

        self.assertIsInstance(result, ProviderTranscriptionResult)
        self.assertEqual(result.provider, "mock")
        self.assertEqual(result.model, "mock-transcription-v1")
        self.assertEqual(result.language, "en")
        self.assertTrue(result.text.strip())
        self.assertEqual(result.confidence, 95.0)
        self.assertEqual(self.provider.call_count, 1)
        self.assertEqual(self.provider.last_content_type, "audio/wav")
        self.assertEqual(self.provider.last_audio_size, len(make_wav_bytes()))

    def test_transcription_has_segments_with_timestamps(self):
        result = self.provider.transcribe(audio_bytes=make_wav_bytes(), content_type="audio/wav")

        self.assertGreaterEqual(len(result.segments), 1)
        for seg in result.segments:
            self.assertIsInstance(seg, TranscriptionSegment)
            self.assertGreaterEqual(seg.start_time, 0)
            self.assertGreaterEqual(seg.end_time, 0)
            self.assertGreaterEqual(seg.end_time, seg.start_time)
            self.assertTrue(seg.text.strip())

    def test_deterministic_output(self):
        result1 = self.provider.transcribe(audio_bytes=make_wav_bytes(), content_type="audio/wav")
        result2 = self.provider.transcribe(audio_bytes=make_wav_bytes(), content_type="audio/wav")

        self.assertEqual(result1.text, result2.text)
        self.assertEqual(result1.language, result2.language)
        self.assertEqual(len(result1.segments), len(result2.segments))

    def test_call_tracking(self):
        self.assertEqual(self.provider.call_count, 0)
        self.provider.transcribe(audio_bytes=make_wav_bytes(), content_type="audio/wav")
        self.assertEqual(self.provider.call_count, 1)
        self.provider.transcribe(audio_bytes=make_mp3_bytes(), content_type="audio/mpeg")
        self.assertEqual(self.provider.call_count, 2)


class TestTranscriptionService(unittest.TestCase):
    """Tests for the TranscriptionService orchestration layer."""

    def setUp(self):
        self.provider = MockTranscriptionProvider()
        self.service = TranscriptionService(provider=self.provider)

    def test_successful_transcription(self):
        result = self.service.transcribe(
            upload_id=UPLOAD_ID,
            filename="recording.wav",
            content_type="audio/wav",
            body=make_wav_bytes(),
        )

        self.assertIsInstance(result, TranscriptionResult)
        self.assertEqual(result.upload_id, UPLOAD_ID)
        self.assertEqual(result.filename, "recording.wav")
        self.assertEqual(result.content_type, "audio/wav")
        self.assertEqual(result.status, "success")
        self.assertTrue(result.text.strip())
        self.assertEqual(result.language, "en")
        self.assertEqual(result.provider, "mock")
        self.assertEqual(result.model, "mock-transcription-v1")
        self.assertEqual(result.errors, [])
        self.assertGreater(len(result.segments), 0)

    def test_empty_audio(self):
        result = self.service.transcribe(
            upload_id=UPLOAD_ID,
            filename="empty.wav",
            content_type="audio/wav",
            body=b"",
        )

        self.assertEqual(result.status, "empty")
        self.assertEqual(result.text, "")
        self.assertTrue(any("empty" in e.lower() for e in result.errors))
        self.assertEqual(result.upload_id, UPLOAD_ID)
        self.assertEqual(result.filename, "empty.wav")

    def test_unsupported_format(self):
        result = self.service.transcribe(
            upload_id=UPLOAD_ID,
            filename="image.png",
            content_type="image/png",
            body=b"\x89PNG\r\n\x1a\n",
        )

        self.assertEqual(result.status, "unsupported")
        self.assertTrue(any("unsupported" in e.lower() for e in result.errors))
        self.assertEqual(result.text, "")
        self.assertEqual(len(result.segments), 0)

    def test_provider_failure(self):
        """Test service handles provider raising an exception."""

        class FailingProvider(AudioTranscriptionProvider):
            def transcribe(self, audio_bytes: bytes, content_type: str) -> ProviderTranscriptionResult:
                raise RuntimeError("Provider internal error")

        service = TranscriptionService(provider=FailingProvider())
        result = service.transcribe(
            upload_id=UPLOAD_ID,
            filename="fail.wav",
            content_type="audio/wav",
            body=make_wav_bytes(),
        )

        self.assertEqual(result.status, "error")
        self.assertTrue(any("failed" in e.lower() for e in result.errors))
        self.assertEqual(result.text, "")

    def test_provider_timeout(self):
        """Test service handles provider timeout."""

        class TimeoutProvider(AudioTranscriptionProvider):
            def transcribe(self, audio_bytes: bytes, content_type: str) -> ProviderTranscriptionResult:
                raise TimeoutError("Transcription timed out")

        service = TranscriptionService(provider=TimeoutProvider())
        result = service.transcribe(
            upload_id=UPLOAD_ID,
            filename="timeout.wav",
            content_type="audio/wav",
            body=make_wav_bytes(),
        )

        self.assertEqual(result.status, "timeout")
        self.assertTrue(any("timeout" in e.lower() for e in result.errors))

    def test_invalid_provider_response(self):
        """Test service handles provider returning wrong type."""

        class BadProvider(AudioTranscriptionProvider):
            def transcribe(self, audio_bytes: bytes, content_type: str) -> ProviderTranscriptionResult:
                return "not a ProviderTranscriptionResult"  # type: ignore[return-value]

        service = TranscriptionService(provider=BadProvider())
        result = service.transcribe(
            upload_id=UPLOAD_ID,
            filename="bad.wav",
            content_type="audio/wav",
            body=make_wav_bytes(),
        )

        self.assertEqual(result.status, "error")
        self.assertTrue(any("invalid" in e.lower() for e in result.errors))

    def test_language_metadata(self):
        """Test that language metadata is preserved."""
        result = self.service.transcribe(
            upload_id=UPLOAD_ID,
            filename="recording.wav",
            content_type="audio/wav",
            body=make_wav_bytes(),
        )

        self.assertEqual(result.language, "en")

    def test_timestamp_handling(self):
        """Test that segments have valid timestamps."""
        result = self.service.transcribe(
            upload_id=UPLOAD_ID,
            filename="recording.wav",
            content_type="audio/wav",
            body=make_wav_bytes(),
        )

        self.assertGreaterEqual(len(result.segments), 1)
        for seg in result.segments:
            self.assertGreaterEqual(seg.start_time, 0)
            self.assertGreaterEqual(seg.end_time, seg.start_time)
            self.assertTrue(seg.text.strip())

    def test_source_reference_preservation(self):
        """Test that upload_id and filename are preserved in result."""
        upload_id = uuid4()
        filename = "patient-interview.mp3"
        result = self.service.transcribe(
            upload_id=upload_id,
            filename=filename,
            content_type="audio/mpeg",
            body=make_mp3_bytes(),
        )

        self.assertEqual(result.upload_id, upload_id)
        self.assertEqual(result.filename, filename)
        self.assertEqual(result.content_type, "audio/mpeg")

    def test_multiple_audio_formats(self):
        """Test that all supported audio formats are accepted."""
        formats = [
            ("audio/wav", make_wav_bytes()),
            ("audio/mpeg", make_mp3_bytes()),
        ]
        for content_type, body in formats:
            result = self.service.transcribe(
                upload_id=UPLOAD_ID,
                filename=f"test.{content_type.split('/')[1]}",
                content_type=content_type,
                body=body,
            )
            self.assertEqual(result.status, "success", f"Failed for {content_type}")
            self.assertTrue(result.text.strip())


class TestTranscriptionContracts(unittest.TestCase):
    """Tests for the transcription result contracts."""

    def test_provider_transcription_result(self):
        result = ProviderTranscriptionResult(
            text="Hello world",
            language="en",
            segments=[
                TranscriptionSegment(start_time=0.0, end_time=3.0, text="Hello world", confidence=95.0),
            ],
            duration_seconds=3.0,
            confidence=95.0,
            provider="mock",
        )
        self.assertEqual(result.text, "Hello world")
        self.assertEqual(result.language, "en")
        self.assertEqual(len(result.segments), 1)
        self.assertEqual(result.segments[0].start_time, 0.0)
        self.assertEqual(result.segments[0].end_time, 3.0)
        self.assertEqual(result.provider, "mock")

    def test_transcription_result_success(self):
        result = TranscriptionResult(
            upload_id=UPLOAD_ID,
            filename="test.wav",
            content_type="audio/wav",
            status="success",
            text="Transcribed text",
            language="en",
            provider="mock",
        )
        self.assertEqual(result.status, "success")
        self.assertEqual(result.upload_id, UPLOAD_ID)
        self.assertEqual(result.filename, "test.wav")
        self.assertEqual(result.text, "Transcribed text")

    def test_transcription_result_empty(self):
        result = TranscriptionResult(
            upload_id=UPLOAD_ID,
            filename="empty.wav",
            content_type="audio/wav",
            status="empty",
            text="",
            provider="mock",
            errors=["Audio file is empty"],
        )
        self.assertEqual(result.status, "empty")
        self.assertTrue(result.errors)

    def test_segment_validation(self):
        """Test that segment end_time must be >= start_time."""
        with self.assertRaises(ValueError):
            TranscriptionSegment(start_time=5.0, end_time=2.0, text="bad segment")


# ============================================================================
# Phase 4: Language-Aware Transcription Tests
# ============================================================================


class TestTranscriptionLanguageHint(unittest.TestCase):
    """Tests for language hint propagation in transcription."""

    def test_transcription_result_language_fields(self):
        """TranscriptionResult has language tracking fields."""
        result = TranscriptionResult(
            upload_id=UPLOAD_ID,
            filename="test.wav",
            content_type="audio/wav",
            status="success",
            text="नमस्ते",
            language="hin",
            requested_language="hi",
            provider_language="hi",
            provider="mock",
        )
        self.assertEqual(result.language, "hin")
        self.assertEqual(result.requested_language, "hi")
        self.assertEqual(result.provider_language, "hi")

    def test_transcription_result_default_language_fields(self):
        """TranscriptionResult language fields default to None."""
        result = TranscriptionResult(
            upload_id=UPLOAD_ID,
            filename="test.wav",
            content_type="audio/wav",
            status="success",
            text="Hello",
            provider="mock",
        )
        self.assertIsNone(result.language)
        self.assertIsNone(result.requested_language)
        self.assertIsNone(result.provider_language)

    def test_uncertain_terms_field(self):
        """TranscriptionResult has uncertain_terms field."""
        result = TranscriptionResult(
            upload_id=UPLOAD_ID,
            filename="test.wav",
            content_type="audio/wav",
            status="success",
            text="Take 500 mg of medicine",
            language="en",
            provider="mock",
            uncertain_terms=["500 mg (unclear_dosage)"],
        )
        self.assertEqual(len(result.uncertain_terms), 1)
        self.assertIn("500 mg", result.uncertain_terms[0])

    def test_mock_provider_accepts_language_hint(self):
        """Mock transcription provider accepts and stores language hint."""
        from app.services.ai.mock_transcription_provider import MockTranscriptionProvider

        provider = MockTranscriptionProvider(transcript_text="नमस्ते डॉक्टर")
        result = provider.transcribe(
            audio_bytes=b"fake audio",
            content_type="audio/wav",
            language="hi",
        )
        self.assertEqual(result.requested_language, "hi")
        self.assertEqual(provider.last_language, "hi")

    def test_unsupported_language_warning(self):
        """Unsupported language hint produces a warning."""
        from app.services.ai.transcription_service import TranscriptionService

        class NoOpProvider(AudioTranscriptionProvider):
            def transcribe(self, audio_bytes: bytes, content_type: str, language: str | None = None) -> ProviderTranscriptionResult:
                return ProviderTranscriptionResult(
                    text="test",
                    language="en",
                    provider="test",
                )

        service = TranscriptionService(provider=NoOpProvider())
        # Set allowed languages to only "en"
        original_allowed = settings.TRANSCRIPTION_ALLOWED_LANGUAGES
        settings.TRANSCRIPTION_ALLOWED_LANGUAGES = "en"
        try:
            result = service.transcribe(
                upload_id=UPLOAD_ID,
                filename="test.wav",
                content_type="audio/wav",
                body=b"fake audio",
                language="hi",
            )
            # Should still succeed but with warning about unsupported language
            self.assertTrue(
                any("hi" in w and "not in allowed list" in w for w in result.warnings),
                f"Expected warning about unsupported language, got: {result.warnings}",
            )
        finally:
            settings.TRANSCRIPTION_ALLOWED_LANGUAGES = original_allowed

    def test_language_hint_propagated_to_provider(self):
        """Language hint is passed from service to provider."""
        from app.services.ai.transcription_service import TranscriptionService

        captured_language = []

        class CapturingProvider(AudioTranscriptionProvider):
            def transcribe(self, audio_bytes: bytes, content_type: str, language: str | None = None) -> ProviderTranscriptionResult:
                captured_language.append(language)
                return ProviderTranscriptionResult(
                    text="test",
                    language="en",
                    requested_language=language,
                    provider_language="en",
                    provider="test",
                )

        service = TranscriptionService(provider=CapturingProvider())
        service.transcribe(
            upload_id=UPLOAD_ID,
            filename="test.wav",
            content_type="audio/wav",
            body=b"fake audio",
            language="hi",
        )
        self.assertEqual(captured_language, ["hi"])

    def test_uncertain_medication_terms_flagged(self):
        """Uncertain medication names and dosages are flagged."""
        from app.services.ai.transcription_service import TranscriptionService

        class UncertainProvider(AudioTranscriptionProvider):
            def transcribe(self, audio_bytes: bytes, content_type: str, language: str | None = None) -> ProviderTranscriptionResult:
                return ProviderTranscriptionResult(
                    text="Take 500 mg of medicine",
                    language="en",
                    provider="test",
                    segments=[
                        TranscriptionSegment(
                            start_time=0.0,
                            end_time=5.0,
                            text="Take 500 mg",
                            confidence=45.0,
                            uncertain=True,
                            uncertainty_reason="unclear_dosage",
                        ),
                        TranscriptionSegment(
                            start_time=5.0,
                            end_time=10.0,
                            text="of medicine",
                            confidence=95.0,
                        ),
                    ],
                    uncertain_terms=["500 mg (unclear_dosage)"],
                )

        service = TranscriptionService(provider=UncertainProvider())
        result = service.transcribe(
            upload_id=UPLOAD_ID,
            filename="test.wav",
            content_type="audio/wav",
            body=b"fake audio",
        )
        self.assertEqual(result.status, "success")
        self.assertEqual(len(result.uncertain_terms), 1)
        self.assertIn("500 mg", result.uncertain_terms[0])
        # Uncertain segment should be flagged
        uncertain_segments = [s for s in result.segments if s.uncertain]
        self.assertEqual(len(uncertain_segments), 1)
        self.assertEqual(uncertain_segments[0].uncertainty_reason, "unclear_dosage")

    def test_source_reference_preserved(self):
        """Transcription result preserves upload source reference."""
        result = TranscriptionResult(
            upload_id=UPLOAD_ID,
            filename="consultation.wav",
            content_type="audio/wav",
            status="success",
            text="Patient consultation audio",
            language="en",
            requested_language="en",
            provider="mock",
        )
        self.assertEqual(result.upload_id, UPLOAD_ID)
        self.assertEqual(result.filename, "consultation.wav")


if __name__ == "__main__":
    unittest.main()
