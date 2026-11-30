from __future__ import annotations

import io
import unittest
from io import BytesIO
from unittest.mock import MagicMock, patch
from uuid import uuid4

from PIL import Image

from app.services.ai.contracts import (
    DraftSection,
    EncounterContext,
    GenerationResult,
    SourceArtifact,
    StructuredDischargeDraft,
)
from app.services.ai.document_extractor import DocumentExtractorService
from app.services.ai.extraction_contracts import DocumentExtractionResult, PageExtraction
from app.services.ai.normalization_contracts import NormalizationResult, NormalizedClinicalData
from app.services.ai.pipeline import PipelineOrchestrator
from app.services.ai.validation_contracts import ValidationResult
from app.services.storage_factory import validate_upload
from app.services.upload_validation import (
    IMAGE_CONTENT_TYPES,
    InvalidUpload,
    validate_file_signature,
)

SUPPORTED_IMAGE_TYPES = [
    ("image/jpeg", "JPEG"),
    ("image/png", "PNG"),
    ("image/tiff", "TIFF"),
    ("image/webp", "WEBP"),
]


class _FakeStorage:
    """Controlled fake storage for upload-validation tests.

    Performs real signature validation (delegating to
    ``app.services.upload_validation.validate_file_signature``) without
    requiring Cloudflare R2 credentials or network access. This lets
    ``validate_upload`` exercise size, checksum and signature checks in CI
    where R2 is not configured.
    """

    def _validate_file_signature(self, content_type: str, body: bytes) -> None:
        from app.services.upload_validation import validate_file_signature

        validate_file_signature(content_type, body)


def image_bytes(fmt: str) -> bytes:
    buffer = BytesIO()
    Image.new("RGB", (20, 20), "white").save(buffer, format=fmt)
    return buffer.getvalue()


class TestImageSignatureValidation(unittest.TestCase):
    def test_supported_image_formats_pass_signature_validation(self):
        for content_type, fmt in SUPPORTED_IMAGE_TYPES:
            with self.subTest(content_type=content_type):
                validate_file_signature(content_type, image_bytes(fmt))
        self.assertEqual(
            IMAGE_CONTENT_TYPES,
            {"image/png", "image/jpeg", "image/tiff", "image/webp"},
        )

    def test_invalid_image_signatures_are_rejected(self):
        mismatches = [
            ("image/jpeg", image_bytes("PNG")),
            ("image/png", image_bytes("JPEG")),
            ("image/tiff", image_bytes("PNG")),
            ("image/webp", image_bytes("JPEG")),
        ]
        for content_type, body in mismatches:
            with self.subTest(content_type=content_type):
                with self.assertRaises(InvalidUpload):
                    validate_file_signature(content_type, body)

    def test_truncated_or_garbage_image_bytes_are_rejected(self):
        for content_type, _fmt in SUPPORTED_IMAGE_TYPES:
            with self.subTest(content_type=content_type):
                with self.assertRaises(InvalidUpload):
                    validate_file_signature(content_type, b"\x00\x01\x02\x03garbage")
                with self.assertRaises(InvalidUpload):
                    validate_file_signature(content_type, b"")

    def test_unsupported_image_type_is_rejected(self):
        with self.assertRaises(InvalidUpload):
            validate_file_signature("image/avif", image_bytes("PNG"))


class TestImageValidationThroughUploadPath(unittest.TestCase):
    def setUp(self):
        super().setUp()
        # Route validate_upload to a controlled fake storage so signature,
        # size and checksum validation run without Cloudflare R2 credentials.
        self._storage_patcher = patch(
            "app.services.storage_factory.get_storage", return_value=_FakeStorage()
        )
        self._storage_patcher.start()

    def tearDown(self):
        self._storage_patcher.stop()
        super().tearDown()

    def test_validate_upload_accepts_valid_images(self):
        for content_type, fmt in SUPPORTED_IMAGE_TYPES:
            body = image_bytes(fmt)
            checksum = __import__("base64").b64encode(__import__("hashlib").sha256(body).digest()).decode("ascii")
            with self.subTest(content_type=content_type):
                validate_upload(content_type, len(body), checksum, body)

    def test_validate_upload_rejects_size_mismatch(self):
        body = image_bytes("PNG")
        checksum = __import__("base64").b64encode(__import__("hashlib").sha256(body).digest()).decode("ascii")
        with self.assertRaises(InvalidUpload):
            validate_upload("image/png", len(body) + 1, checksum, body)

    def test_validate_upload_rejects_checksum_mismatch(self):
        body = image_bytes("PNG")
        with self.assertRaises(InvalidUpload):
            validate_upload("image/png", len(body), "AAAA", body)

    def test_validate_upload_rejects_invalid_image_signature(self):
        with self.assertRaises(InvalidUpload):
            validate_upload("image/png", 4, __import__("base64").b64encode(__import__("hashlib").sha256(b"abcd").digest()).decode("ascii"), b"abcd")


class TestImageExtraction(unittest.TestCase):
    def _make_ocr(self, text: str, available: bool = True, success: bool = True):
        ocr = MagicMock()
        ocr.is_available.return_value = available
        ocr.ocr_image.return_value = MagicMock(
            success=success, text=text, words=[], warnings=[],
        )
        return ocr

    def test_each_supported_image_format_extracts_via_ocr(self):
        for content_type, fmt in SUPPORTED_IMAGE_TYPES:
            with self.subTest(content_type=content_type):
                ocr = self._make_ocr("Patient name: Jane Doe")
                upload_id = uuid4()
                result = DocumentExtractorService(ocr_service=ocr).extract(
                    upload_id=upload_id, filename=f"note.{fmt.lower()}",
                    content_type=content_type, body=image_bytes(fmt),
                )
                self.assertEqual(result.status, "success")
                self.assertEqual(result.content_type, content_type)
                self.assertEqual(result.pages[0].source_reference, f"upload:{upload_id}#page:1")
                self.assertTrue(result.pages[0].ocr_applied)
                ocr.ocr_image.assert_called_once()

    def test_corrupted_image_returns_corrupted_not_success(self):
        upload_id = uuid4()
        result = DocumentExtractorService(ocr_service=self._make_ocr("x")).extract(
            upload_id=upload_id, filename="bad.png", content_type="image/png",
            body=b"this is not a real image",
        )
        self.assertEqual(result.status, "corrupted")
        self.assertIn("could not be decoded", (result.errors or [""])[0].lower())

    def test_ocr_unavailable_returns_error_not_silent_success(self):
        upload_id = uuid4()
        result = DocumentExtractorService(ocr_service=self._make_ocr("x", available=False)).extract(
            upload_id=upload_id, filename="note.png", content_type="image/png",
            body=image_bytes("PNG"),
        )
        self.assertEqual(result.status, "error")
        self.assertIn("OCR is unavailable", (result.errors or [""])[0])

    def test_ocr_empty_text_returns_empty_not_silent_success(self):
        upload_id = uuid4()
        result = DocumentExtractorService(ocr_service=self._make_ocr("", success=True)).extract(
            upload_id=upload_id, filename="note.png", content_type="image/png",
            body=image_bytes("PNG"),
        )
        self.assertEqual(result.status, "empty")
        self.assertTrue(result.pages[0].is_blank)
        self.assertTrue(result.pages[0].is_image_only)


class TestMultiImageEncounterPipeline(unittest.TestCase):
    def _make_context(self, upload_ids):
        artifacts = []
        for index, upload_id in enumerate(upload_ids):
            fmt = ["JPEG", "PNG", "TIFF"][index % 3]
            content_type = {"JPEG": "image/jpeg", "PNG": "image/png", "TIFF": "image/tiff"}[fmt]
            artifacts.append(SourceArtifact(
                upload_id=upload_id, kind="document",
                filename=f"note-{index}.{fmt.lower()}", content_type=content_type,
                status="clean", source_reference=f"upload:{upload_id}",
                storage_key=f"discharge-uploads/{uuid4()}/quarantine/{upload_id}",
            ))
        return EncounterContext(
            tenant_id=uuid4(), encounter_id=uuid4(), patient_id=uuid4(),
            encounter_number="ENC-001", template_type="standard",
            artifacts=artifacts,
        )

    def test_multiple_images_in_one_encounter_are_all_processed(self):
        upload_ids = [uuid4() for _ in range(3)]
        context = self._make_context(upload_ids)

        call_count = {uid: 0 for uid in upload_ids}

        class MockExtractor:
            def extract(self, *, upload_id, filename, content_type, body):
                call_count[upload_id] += 1
                return DocumentExtractionResult(
                    upload_id=upload_id, filename=filename, content_type=content_type,
                    status="success",
                    pages=[
                        PageExtraction(
                            page_number=1,
                            text=f"Clinical text from {filename}",
                            source_reference=f"upload:{upload_id}#page:1",
                            ocr_applied=True,
                        )
                    ],
                    full_text=f"Clinical text from {filename}",
                    page_count=1,
                )

        mock_db = MagicMock()
        orchestrator = PipelineOrchestrator(
            transcription_service=None,
            document_extractor=DocumentExtractorService(ocr_service=None),
            normalization_service=None,
            generation_service=None,
            validation_service=None,
        )
        # Route every image content type to the mock extractor so each image
        # upload is extracted independently.
        for content_type in ("image/jpeg", "image/png", "image/tiff", "image/webp"):
            orchestrator.document_extractor._extractors[content_type] = MockExtractor()

        class MockNormalizationService:
            def normalize(self, context):
                return NormalizationResult(
                    encounter_id=context.encounter_id,
                    status="success",
                    data=NormalizedClinicalData(
                        encounter_id=context.encounter_id,
                        source_references=[f"upload:{uid}#page:1" for uid in upload_ids],
                    ),
                    provider="mock", model="mock",
                )

        orchestrator.normalization_service = MockNormalizationService()

        draft = StructuredDischargeDraft(
            status="draft",
            sections={
                "patient_and_encounter_details": DraftSection(text="Summarised from multiple images.")
            },
            requires_clinician_review=True,
        )
        generation_result = GenerationResult(
            provider="mock", model="mock", draft=draft,
            input_artifact_ids=list(upload_ids),
        )

        class MockGenerationService:
            def generate(self, normalization_result):
                return generation_result

        orchestrator.generation_service = MockGenerationService()

        class MockValidationService:
            def validate(self, normalization_result, generation_result):
                return ValidationResult(
                    encounter_id=normalization_result.encounter_id,
                    status="valid", issues=[], can_proceed_to_review=True,
                )

        orchestrator.validation_service = MockValidationService()

        class MockStorage:
            def read_private_object(self, storage_key, content_type, tenant_id=None):
                return b"fake image body"

        with patch("app.services.ai.pipeline.build_encounter_context", return_value=context), \
             patch("app.services.ai.pipeline.get_upload_storage", return_value=MockStorage()), \
             patch("app.services.ai.pipeline.save_document_extraction"), \
             patch("app.services.ai.pipeline.save_generation_run"), \
             patch("app.services.ai.pipeline.save_draft_version"), \
             patch("app.services.ai.pipeline.save_normalization_run"), \
             patch("app.services.ai.pipeline.save_validation_result"), \
             patch("app.services.ai.pipeline.record_event"):
            result = orchestrator.process_encounter(
                db=mock_db, tenant_id=context.tenant_id,
                encounter_id=context.encounter_id,
            )

        # Every image upload was extracted independently; none were discarded.
        self.assertEqual(result.status, "success")
        self.assertEqual(result.stage_statuses["extract_documents"], "success")
        self.assertEqual(result.stage_statuses["ocr"], "success")
        for uid in upload_ids:
            self.assertEqual(call_count[uid], 1, f"upload {uid} was not extracted")


if __name__ == "__main__":
    unittest.main()
