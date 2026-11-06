from __future__ import annotations

from abc import ABC, abstractmethod
from typing import Literal, Optional
from uuid import UUID

from app.services.ai.extraction_contracts import (
    DocumentExtractionResult,
    ExtractionStatus,
    PageExtraction,
)
from app.services.ai.ocr_interface import OcrServiceInterface

SUPPORTED_DOCUMENT_CONTENT_TYPES = frozenset({
    "application/pdf",
    "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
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

    Supported formats: PDF, DOCX. Unsupported formats return an
    "unsupported" status result without attempting extraction.

    PDF extraction can optionally use an OCR service for scanned pages.
    """

    def __init__(self, ocr_service: Optional[OcrServiceInterface] = None) -> None:
        from app.services.ai.docx_extractor import DocxExtractor
        from app.services.ai.pdf_extractor import PdfExtractor

        self._ocr_service = ocr_service
        self._extractors: dict[str, DocumentExtractorInterface] = {
            "application/pdf": PdfExtractor(ocr_service=ocr_service),
            "application/vnd.openxmlformats-officedocument.wordprocessingml.document": DocxExtractor(),
        }

    def extract(self, *, upload_id: UUID, filename: str, content_type: str, body: bytes) -> DocumentExtractionResult:
        normalized = (content_type or "").lower().strip()

        if normalized not in SUPPORTED_DOCUMENT_CONTENT_TYPES:
            return DocumentExtractionResult(
                upload_id=upload_id,
                filename=filename,
                content_type=content_type,
                status="unsupported",
                errors=[f"Unsupported document content type: {content_type}"],
            )

        extractor = self._extractors[normalized]
        return extractor.extract(upload_id=upload_id, filename=filename, body=body)
