from __future__ import annotations

from abc import ABC, abstractmethod

from app.services.ai.ocr_contracts import OcrResult


class OcrServiceInterface(ABC):
    """Abstract interface for OCR services.

    Implementations handle OCR on page images and return an OcrResult.
    Keep independent of PDF/DOCX extraction logic.
    """

    @abstractmethod
    def ocr_image(self, *, image_bytes: bytes, image_format: str = "PNG") -> OcrResult:
        """Run OCR on a single page image.

        Args:
            image_bytes: Raw image bytes.
            image_format: Image format hint (e.g. "PNG", "JPEG").

        Returns:
            OcrResult with recognized text, confidence, and any errors/warnings.
        """
        raise NotImplementedError

    @abstractmethod
    def is_available(self) -> bool:
        """Return True if the OCR engine is installed and usable."""
        raise NotImplementedError
