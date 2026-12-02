from __future__ import annotations

import random
import time
from abc import ABC, abstractmethod
from typing import Literal, Optional
from uuid import UUID

from app.core.config import settings
from app.core.performance import measure_operation
from app.services.ai.extraction_contracts import (
    DocumentExtractionResult,
    ExtractionStatus,
    PageExtraction,
)
from app.services.ai.ocr_interface import OcrServiceInterface

SUPPORTED_DOCUMENT_CONTENT_TYPES = frozenset({
    "application/pdf",
    "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    "image/png", "image/jpeg", "image/tiff", "image/webp",
})


class DocumentExtractorInterface(ABC):
    """Common interface for document text extraction.

    Implementations handle a specific document format and return a
    DocumentExtractionResult. Keep independent of AI provider logic.
    """

    @abstractmethod
    def extract(self, *, upload_id: UUID, filename: str, content_type: str, body: bytes) -> DocumentExtractionResult:
        raise NotImplementedError


class DocumentExtractorService(DocumentExtractorInterface):
    """Routes document extraction to the format-specific extractor.

    Supported formats: PDF, DOCX, and OCR-processed images. Unsupported formats return an
    "unsupported" status result without attempting extraction.

    PDF extraction can optionally use an OCR service for scanned pages.
    """

    def __init__(self, ocr_service: Optional[OcrServiceInterface] = None) -> None:
        from app.services.ai.docx_extractor import DocxExtractor
        from app.services.ai.image_extractor import ImageExtractor
        from app.services.ai.xlsx_extractor import XlsxExtractor
        from app.services.ai.pdf_extractor import PdfExtractor

        self._ocr_service = ocr_service
        self._extractors: dict[str, DocumentExtractorInterface] = {
            "application/pdf": PdfExtractor(ocr_service=ocr_service),
            "application/vnd.openxmlformats-officedocument.wordprocessingml.document": DocxExtractor(),
            "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet": XlsxExtractor(),
            "image/png": ImageExtractor(ocr_service),
            "image/jpeg": ImageExtractor(ocr_service),
            "image/tiff": ImageExtractor(ocr_service),
            "image/webp": ImageExtractor(ocr_service),
        }

    @measure_operation("document_processing.document_extraction")
    def extract(self, *, upload_id: UUID, filename: str, content_type: str, body: bytes) -> DocumentExtractionResult:
        normalized = (content_type or "").lower().strip()

        if normalized == "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet":
            return self._extractors[normalized].extract(upload_id=upload_id, filename=filename, body=body)
        if normalized.startswith("image/") and normalized in self._extractors:
            return self._extractors[normalized].extract(upload_id=upload_id, filename=filename, content_type=normalized, body=body)
        if normalized not in SUPPORTED_DOCUMENT_CONTENT_TYPES:
            return DocumentExtractionResult(
                upload_id=upload_id,
                filename=filename,
                content_type=content_type,
                status="unsupported",
                errors=[f"Unsupported document content type: {content_type}"],
            )

        extractor = self._extractors[normalized]

        # Read retry configuration at extraction time (allows test overrides)
        max_retries = settings.EXTRACTION_MAX_RETRIES
        base_seconds = settings.EXTRACTION_RETRY_BASE_SECONDS
        max_seconds = settings.EXTRACTION_RETRY_MAX_SECONDS
        jitter_seconds = settings.EXTRACTION_RETRY_JITTER_SECONDS

        # Attempt extraction with bounded retries for transient failures only.
        # Retryable failures (status="error" with retryable=True) are retried
        # with exponential backoff. Permanent failures (corrupted, unsupported,
        # empty, timeout) and non-retryable errors are returned immediately.
        last_result: DocumentExtractionResult | None = None
        for attempt in range(max_retries + 1):
            result = extractor.extract(upload_id=upload_id, filename=filename, body=body)
            last_result = result

            # Permanent or terminal statuses: do not retry.
            if result.status in ("success", "empty", "corrupted", "unsupported", "timeout"):
                return result

            # status="error": retry only if marked retryable.
            if result.status == "error" and result.retryable:
                if attempt < max_retries:
                    jitter = random.uniform(0, jitter_seconds)
                    delay = min(base_seconds * (2 ** attempt) + jitter, max_seconds)
                    time.sleep(delay)
                    continue
                # Exhausted retries: return the last error result as permanent.
                result.retryable = False
                return result

            # Non-retryable error: do not retry.
            return result

        # Should not reach here, but return last result as a safety net.
        return last_result if last_result is not None else DocumentExtractionResult(
            upload_id=upload_id,
            filename=filename,
            content_type=content_type,
            status="error",
            errors=["Extraction failed after retries were exhausted"],
        )
