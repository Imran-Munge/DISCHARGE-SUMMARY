from __future__ import annotations

from io import BytesIO
from uuid import UUID

from PIL import Image, UnidentifiedImageError

from app.services.ai.extraction_contracts import DocumentExtractionResult, PageExtraction
from app.services.ai.ocr_interface import OcrServiceInterface


class ImageExtractor:
    """Extract text from uploaded images through the configured OCR engine."""

    def __init__(self, ocr_service: OcrServiceInterface | None) -> None:
        self._ocr_service = ocr_service

    def extract(self, *, upload_id: UUID, filename: str, body: bytes, content_type: str = "image/png") -> DocumentExtractionResult:
        base = dict(upload_id=upload_id, filename=filename, content_type=content_type)
        try:
            with Image.open(BytesIO(body)) as image:
                image.load()
                if image.width * image.height > 50_000_000:
                    return DocumentExtractionResult(**base, status="unsupported", errors=["Image exceeds the 50 megapixel processing limit"])
                image_format = image.format or "PNG"
        except (UnidentifiedImageError, OSError, ValueError):
            return DocumentExtractionResult(**base, status="corrupted", errors=["Image could not be decoded"])

        if self._ocr_service is None or not self._ocr_service.is_available():
            return DocumentExtractionResult(**base, status="error", errors=["Image OCR is unavailable"])
        result = self._ocr_service.ocr_image(image_bytes=body, image_format=image_format)
        if not result.success:
            return DocumentExtractionResult(**base, status="error", errors=[result.error or "Image OCR failed"], warnings=result.warnings)
        text = result.text.strip()
        if not text:
            page = PageExtraction(page_number=1, source_reference=f"upload:{upload_id}#page:1", is_blank=True, is_image_only=True, ocr_applied=True)
            return DocumentExtractionResult(**base, status="empty", pages=[page], page_count=1, warnings=[*result.warnings, "Image OCR produced no usable text"])
        page = PageExtraction(
            page_number=1, text=text, source_reference=f"upload:{upload_id}#page:1",
            ocr_applied=True, ocr_words=result.words, is_image_only=True,
        )
        return DocumentExtractionResult(**base, status="success", pages=[page], full_text=text, page_count=1, warnings=result.warnings)
