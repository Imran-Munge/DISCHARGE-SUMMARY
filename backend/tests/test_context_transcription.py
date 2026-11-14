"""Unit tests for audio transcription integration into EncounterContext."""

from __future__ import annotations

import io
import unittest
from unittest.mock import MagicMock, patch
from uuid import uuid4

from app.services.ai.context import build_encounter_context
from app.services.ai.contracts import EncounterContext, SourceArtifact
from app.services.ai.mock_transcription_provider import MockTranscriptionProvider
from app.services.ai.transcription_service import TranscriptionService
from app.services.storage import StorageUnavailable

TENANT_ID = uuid4()
ENCOUNTER_ID = uuid4()


def _make_upload(upload_id: uuid4, filename: str, content_type: str, status: str = "clean", storage_key: str | None = None):
    """Create a mock UploadObject."""
    upload = MagicMock()
    upload.id = upload_id
    upload.tenant_id = TENANT_ID
    upload.encounter_id = ENCOUNTER_ID
    upload.original_filename = filename
    upload.content_type = content_type
    upload.status = status
    upload.storage_key = storage_key or f"authenticated/{TENANT_ID}/{upload_id}"
    return upload


def _make_encounter(encounter_id: uuid4 = ENCOUNTER_ID):
    """Create a mock Encounter."""
    encounter = MagicMock()
    encounter.id = encounter_id
    encounter.tenant_id = TENANT_ID
    encounter.patient_id = uuid4()
    encounter.encounter_number = "ENC-2026-ABCD1234"
    return encounter


def _make_summary(template_type: str = "standard"):
    """Create a mock DischargeSummary."""
    summary = MagicMock()
    summary.template_type = template_type
    summary.clinical_notes = None
    return summary


def _make_db_session(encounter, summary, uploads):
    """Create a mock SQLAlchemy session that returns the given objects.

    Returns all encounter uploads; eligibility is evaluated by the context builder.
    """
    db = MagicMock()

    # db.scalar(select(Encounter).where(...)) returns encounter
    # db.scalar(select(DischargeSummary).where(...)) returns summary
    db.scalar.side_effect = [encounter, summary]

    # db.scalars(select(UploadObject).where(...)).all() returns only clean uploads
    scalars_mock = MagicMock()
    scalars_mock.all.return_value = uploads
    db.scalars.return_value = scalars_mock

    return db


class TestContextTranscriptionIntegration(unittest.TestCase):
    """Tests for audio transcription integration into EncounterContext."""

    def setUp(self):
        self.upload_id_1 = uuid4()
        self.upload_id_2 = uuid4()

    def test_audio_upload_becomes_transcript(self):
        """Clean audio upload with successful transcription produces a transcript."""
        audio_upload = _make_upload(
            self.upload_id_1, "recording.wav", "audio/wav",
            storage_key=f"authenticated/{TENANT_ID}/{self.upload_id_1}",
        )
        db = _make_db_session(_make_encounter(), _make_summary(), [audio_upload])

        provider = MockTranscriptionProvider()
        service = TranscriptionService(provider=provider)

        with patch(
            "app.services.ai.context.CloudinaryUploadStorage"
        ) as mock_storage_cls:
            mock_storage = MagicMock()
            mock_storage.read_private_object.return_value = b"fake-wav-bytes"
            mock_storage_cls.return_value = mock_storage

            context = build_encounter_context(
                db, tenant_id=TENANT_ID, encounter_id=ENCOUNTER_ID,
                transcription_service=service,
            )

        self.assertIsInstance(context, EncounterContext)
        self.assertEqual(len(context.transcripts), 1)
        self.assertIn("Mock transcription", context.transcripts[0])
        # Source artifact uses upload:{uuid} convention
        audio_artifacts = [a for a in context.artifacts if a.kind == "audio"]
        self.assertEqual(len(audio_artifacts), 1)
        self.assertEqual(audio_artifacts[0].source_reference, f"upload:{self.upload_id_1}")
        self.assertEqual(audio_artifacts[0].upload_id, self.upload_id_1)

    def test_multiple_audio_uploads(self):
        """Multiple clean audio uploads each produce a transcript."""
        upload_1 = _make_upload(
            self.upload_id_1, "rec1.wav", "audio/wav",
            storage_key=f"authenticated/{TENANT_ID}/{self.upload_id_1}",
        )
        upload_2 = _make_upload(
            self.upload_id_2, "rec2.mp3", "audio/mpeg",
            storage_key=f"authenticated/{TENANT_ID}/{self.upload_id_2}",
        )
        db = _make_db_session(_make_encounter(), _make_summary(), [upload_1, upload_2])

        provider = MockTranscriptionProvider()
        service = TranscriptionService(provider=provider)

        call_count = [0]
        def fake_read(asset_id, content_type):
            call_count[0] += 1
            return b"fake-audio-bytes"

        with patch(
            "app.services.ai.context.CloudinaryUploadStorage"
        ) as mock_storage_cls:
            mock_storage = MagicMock()
            mock_storage.read_private_object.side_effect = fake_read
            mock_storage_cls.return_value = mock_storage

            context = build_encounter_context(
                db, tenant_id=TENANT_ID, encounter_id=ENCOUNTER_ID,
                transcription_service=service,
            )

        self.assertEqual(len(context.transcripts), 2)
        self.assertEqual(call_count[0], 2)
        # Both source references follow upload:{uuid}
        refs = {a.source_reference for a in context.artifacts if a.kind == "audio"}
        self.assertEqual(refs, {f"upload:{self.upload_id_1}", f"upload:{self.upload_id_2}"})

    def test_no_transcription_service(self):
        """Without a transcription service, audio uploads are artifacts but no transcripts."""
        audio_upload = _make_upload(
            self.upload_id_1, "recording.wav", "audio/wav",
            storage_key=f"authenticated/{TENANT_ID}/{self.upload_id_1}",
        )
        db = _make_db_session(_make_encounter(), _make_summary(), [audio_upload])

        context = build_encounter_context(
            db, tenant_id=TENANT_ID, encounter_id=ENCOUNTER_ID,
        )

        self.assertEqual(len(context.transcripts), 0)
        # Audio artifact still present
        audio_artifacts = [a for a in context.artifacts if a.kind == "audio"]
        self.assertEqual(len(audio_artifacts), 1)
        self.assertEqual(audio_artifacts[0].source_reference, f"upload:{self.upload_id_1}")

    def test_empty_transcription_result(self):
        """Empty transcription result adds no transcript but may add warnings."""
        audio_upload = _make_upload(
            self.upload_id_1, "empty.wav", "audio/wav",
            storage_key=f"authenticated/{TENANT_ID}/{self.upload_id_1}",
        )
        db = _make_db_session(_make_encounter(), _make_summary(), [audio_upload])

        # Mock provider that returns empty text
        class EmptyProvider:
            def transcribe(self, audio_bytes: bytes, content_type: str):
                from app.services.ai.transcription_contracts import ProviderTranscriptionResult
                return ProviderTranscriptionResult(
                    text="", language="en", segments=[], provider="empty", model="empty-v1"
                )

        service = TranscriptionService(provider=EmptyProvider())

        with patch(
            "app.services.ai.context.CloudinaryUploadStorage"
        ) as mock_storage_cls:
            mock_storage = MagicMock()
            mock_storage.read_private_object.return_value = b"fake-wav-bytes"
            mock_storage_cls.return_value = mock_storage

            context = build_encounter_context(
                db, tenant_id=TENANT_ID, encounter_id=ENCOUNTER_ID,
                transcription_service=service,
            )

        self.assertEqual(len(context.transcripts), 0)
        self.assertEqual(len(context.artifacts), 1)

    def test_unsupported_audio_format(self):
        """Unsupported audio format produces no transcript."""
        audio_upload = _make_upload(
            self.upload_id_1, "image.png", "image/png",
            storage_key=f"authenticated/{TENANT_ID}/{self.upload_id_1}",
        )
        db = _make_db_session(_make_encounter(), _make_summary(), [audio_upload])

        provider = MockTranscriptionProvider()
        service = TranscriptionService(provider=provider)

        with patch(
            "app.services.ai.context.CloudinaryUploadStorage"
        ) as mock_storage_cls:
            mock_storage = MagicMock()
            mock_storage.read_private_object.return_value = b"fake-bytes"
            mock_storage_cls.return_value = mock_storage

            context = build_encounter_context(
                db, tenant_id=TENANT_ID, encounter_id=ENCOUNTER_ID,
                transcription_service=service,
            )

        self.assertEqual(len(context.transcripts), 0)
        # Still an artifact but kind is not audio (it's unsupported)
        audio_artifacts = [a for a in context.artifacts if a.kind == "audio"]
        self.assertEqual(len(audio_artifacts), 0)

    def test_provider_failure(self):
        """Provider failure does not crash context construction."""
        audio_upload = _make_upload(
            self.upload_id_1, "fail.wav", "audio/wav",
            storage_key=f"authenticated/{TENANT_ID}/{self.upload_id_1}",
        )
        db = _make_db_session(_make_encounter(), _make_summary(), [audio_upload])

        class FailingProvider:
            def transcribe(self, audio_bytes: bytes, content_type: str):
                raise RuntimeError("Provider internal error")

        service = TranscriptionService(provider=FailingProvider())

        with patch(
            "app.services.ai.context.CloudinaryUploadStorage"
        ) as mock_storage_cls:
            mock_storage = MagicMock()
            mock_storage.read_private_object.return_value = b"fake-wav-bytes"
            mock_storage_cls.return_value = mock_storage

            context = build_encounter_context(
                db, tenant_id=TENANT_ID, encounter_id=ENCOUNTER_ID,
                transcription_service=service,
            )

        self.assertEqual(len(context.transcripts), 0)
        self.assertEqual(len(context.artifacts), 1)
        # Warning should mention the failure
        self.assertTrue(any("failed" in w.lower() for w in context.warnings))

    def test_provider_timeout(self):
        """Provider timeout does not crash context construction."""
        audio_upload = _make_upload(
            self.upload_id_1, "timeout.wav", "audio/wav",
            storage_key=f"authenticated/{TENANT_ID}/{self.upload_id_1}",
        )
        db = _make_db_session(_make_encounter(), _make_summary(), [audio_upload])

        class TimeoutProvider:
            def transcribe(self, audio_bytes: bytes, content_type: str):
                raise TimeoutError("Transcription timed out")

        service = TranscriptionService(provider=TimeoutProvider())

        with patch(
            "app.services.ai.context.CloudinaryUploadStorage"
        ) as mock_storage_cls:
            mock_storage = MagicMock()
            mock_storage.read_private_object.return_value = b"fake-wav-bytes"
            mock_storage_cls.return_value = mock_storage

            context = build_encounter_context(
                db, tenant_id=TENANT_ID, encounter_id=ENCOUNTER_ID,
                transcription_service=service,
            )

        self.assertEqual(len(context.transcripts), 0)
        self.assertEqual(len(context.artifacts), 1)
        self.assertTrue(any("timeout" in w.lower() for w in context.warnings))

    def test_ready_upload_is_eligible_when_scanning_is_disabled(self):
        """Validated ready uploads are usable without claiming scan completion."""
        ready_upload = _make_upload(
            self.upload_id_1, "ready.wav", "audio/wav",
            status="ready",
            storage_key=f"authenticated/{TENANT_ID}/{self.upload_id_1}",
        )
        db = _make_db_session(_make_encounter(), _make_summary(), [ready_upload])

        provider = MockTranscriptionProvider()
        service = TranscriptionService(provider=provider)

        from app.core.config import settings
        with patch.object(settings, "MALWARE_SCANNING_ENABLED", False):
            context = build_encounter_context(
                db, tenant_id=TENANT_ID, encounter_id=ENCOUNTER_ID,
                transcription_service=service,
            )

        self.assertEqual(len(context.artifacts), 1)
        self.assertEqual(context.artifacts[0].status, "ready")

    def test_quarantined_upload_is_not_eligible_when_scanning_is_disabled(self):
        """Quarantined files remain blocked even when scanning is turned off."""
        quarantined_upload = _make_upload(
            self.upload_id_1, "quarantined.pdf", "application/pdf",
            status="quarantined",
        )
        db = _make_db_session(_make_encounter(), _make_summary(), [quarantined_upload])

        from app.core.config import settings
        with patch.object(settings, "MALWARE_SCANNING_ENABLED", False):
            context = build_encounter_context(
                db, tenant_id=TENANT_ID, encounter_id=ENCOUNTER_ID,
            )

        self.assertEqual(context.artifacts, [])

    def test_ready_upload_is_not_eligible_when_scanning_is_enabled(self):
        """Previously ready uploads must be scanned before processing is allowed."""
        from app.core.config import settings

        ready_upload = _make_upload(
            self.upload_id_1, "ready.pdf", "application/pdf", status="ready",
        )
        db = _make_db_session(_make_encounter(), _make_summary(), [ready_upload])

        with patch.object(settings, "MALWARE_SCANNING_ENABLED", True):
            context = build_encounter_context(
                db, tenant_id=TENANT_ID, encounter_id=ENCOUNTER_ID,
            )

        self.assertEqual(context.artifacts, [])

    def test_quarantined_upload_is_not_eligible_when_scanning_is_enabled(self):
        from app.core.config import settings

        quarantined_upload = _make_upload(
            self.upload_id_1, "quarantined.pdf", "application/pdf", status="quarantined",
        )
        db = _make_db_session(_make_encounter(), _make_summary(), [quarantined_upload])
        with patch.object(settings, "MALWARE_SCANNING_ENABLED", True):
            context = build_encounter_context(db, tenant_id=TENANT_ID, encounter_id=ENCOUNTER_ID)
        self.assertEqual(context.artifacts, [])

    def test_rejected_upload_excluded(self):
        """Rejected uploads are not transcribed or included as audio artifacts."""
        rejected_upload = _make_upload(
            self.upload_id_1, "rejected.wav", "audio/wav",
            status="rejected",
            storage_key=f"authenticated/{TENANT_ID}/{self.upload_id_1}",
        )
        db = _make_db_session(_make_encounter(), _make_summary(), [rejected_upload])

        provider = MockTranscriptionProvider()
        service = TranscriptionService(provider=provider)

        context = build_encounter_context(
            db, tenant_id=TENANT_ID, encounter_id=ENCOUNTER_ID,
            transcription_service=service,
        )

        self.assertEqual(len(context.transcripts), 0)
        self.assertEqual(len(context.artifacts), 0)

    def test_document_uploads_unaffected(self):
        """Document uploads remain as artifacts without transcription attempts."""
        doc_upload = _make_upload(
            self.upload_id_1, "note.pdf", "application/pdf",
            storage_key=f"authenticated/{TENANT_ID}/{self.upload_id_1}",
        )
        db = _make_db_session(_make_encounter(), _make_summary(), [doc_upload])

        provider = MockTranscriptionProvider()
        service = TranscriptionService(provider=provider)

        context = build_encounter_context(
            db, tenant_id=TENANT_ID, encounter_id=ENCOUNTER_ID,
            transcription_service=service,
        )

        self.assertEqual(len(context.transcripts), 0)
        doc_artifacts = [a for a in context.artifacts if a.kind == "document"]
        self.assertEqual(len(doc_artifacts), 1)
        self.assertEqual(doc_artifacts[0].source_reference, f"upload:{self.upload_id_1}")
        # Provider should not have been called
        self.assertEqual(provider.call_count, 0)

    def test_mixed_audio_and_documents(self):
        """Mixed audio and document uploads: only audio is transcribed."""
        audio_upload = _make_upload(
            self.upload_id_1, "rec.wav", "audio/wav",
            storage_key=f"authenticated/{TENANT_ID}/{self.upload_id_1}",
        )
        doc_upload = _make_upload(
            uuid4(), "note.pdf", "application/pdf",
            storage_key=f"authenticated/{TENANT_ID}/{uuid4()}",
        )
        db = _make_db_session(_make_encounter(), _make_summary(), [audio_upload, doc_upload])

        provider = MockTranscriptionProvider()
        service = TranscriptionService(provider=provider)

        with patch(
            "app.services.ai.context.CloudinaryUploadStorage"
        ) as mock_storage_cls:
            mock_storage = MagicMock()
            mock_storage.read_private_object.return_value = b"fake-wav-bytes"
            mock_storage_cls.return_value = mock_storage

            context = build_encounter_context(
                db, tenant_id=TENANT_ID, encounter_id=ENCOUNTER_ID,
                transcription_service=service,
            )

        self.assertEqual(len(context.transcripts), 1)
        self.assertEqual(len(context.artifacts), 2)
        audio_artifacts = [a for a in context.artifacts if a.kind == "audio"]
        doc_artifacts = [a for a in context.artifacts if a.kind == "document"]
        self.assertEqual(len(audio_artifacts), 1)
        self.assertEqual(len(doc_artifacts), 1)
        # Provider called once (for audio only)
        self.assertEqual(provider.call_count, 1)

    def test_storage_unavailable_graceful(self):
        """Storage unavailable does not crash context construction."""
        audio_upload = _make_upload(
            self.upload_id_1, "rec.wav", "audio/wav",
            storage_key=f"authenticated/{TENANT_ID}/{self.upload_id_1}",
        )
        db = _make_db_session(_make_encounter(), _make_summary(), [audio_upload])

        provider = MockTranscriptionProvider()
        service = TranscriptionService(provider=provider)

        with patch(
            "app.services.ai.context.CloudinaryUploadStorage"
        ) as mock_storage_cls:
            mock_storage_cls.side_effect = StorageUnavailable("Storage not configured")

            context = build_encounter_context(
                db, tenant_id=TENANT_ID, encounter_id=ENCOUNTER_ID,
                transcription_service=service,
            )

        self.assertEqual(len(context.transcripts), 0)
        # Artifact still present
        self.assertEqual(len(context.artifacts), 1)
        self.assertTrue(any("storage" in w.lower() for w in context.warnings))

    def test_ready_upload_is_included_but_rejected_upload_is_not(self):
        """Disabled-scanning policy accepts ready uploads without including rejected files."""
        clean_upload = _make_upload(
            self.upload_id_1, "note.pdf", "application/pdf",
            storage_key=f"authenticated/{TENANT_ID}/{self.upload_id_1}",
        )
        ready_upload = _make_upload(
            self.upload_id_2, "ready.pdf", "application/pdf",
            status="ready",
            storage_key=f"authenticated/{TENANT_ID}/{self.upload_id_2}",
        )
        rejected_upload = _make_upload(
            uuid4(), "rej.pdf", "application/pdf",
            status="rejected",
            storage_key=f"authenticated/{TENANT_ID}/{uuid4()}",
        )
        db = _make_db_session(
            _make_encounter(), _make_summary(),
            [clean_upload, ready_upload, rejected_upload],
        )

        context = build_encounter_context(
            db, tenant_id=TENANT_ID, encounter_id=ENCOUNTER_ID,
        )

        self.assertEqual(len(context.artifacts), 2)
        self.assertEqual(context.artifacts[0].upload_id, self.upload_id_1)
        self.assertEqual(context.artifacts[1].upload_id, self.upload_id_2)
        self.assertEqual(
            context.artifacts[0].storage_key,
            f"authenticated/{TENANT_ID}/{self.upload_id_1}",
        )

    def test_clean_artifact_storage_key_populated(self):
        """Clean document artifact carries its storage_key for downstream reads."""
        clean_upload = _make_upload(
            self.upload_id_1, "note.pdf", "application/pdf",
            storage_key=f"authenticated/{TENANT_ID}/{self.upload_id_1}",
        )
        db = _make_db_session(_make_encounter(), _make_summary(), [clean_upload])

        context = build_encounter_context(
            db, tenant_id=TENANT_ID, encounter_id=ENCOUNTER_ID,
        )

        self.assertEqual(len(context.artifacts), 1)
        artifact = context.artifacts[0]
        self.assertEqual(artifact.storage_key, f"authenticated/{TENANT_ID}/{self.upload_id_1}")
        self.assertEqual(artifact.upload_id, self.upload_id_1)


if __name__ == "__main__":
    unittest.main()
