from __future__ import annotations

import io
import logging
import uuid
from uuid import UUID

import pytesseract
from PIL import Image, UnidentifiedImageError

from app.services.ai.ocr_contracts import OcrResult, OcrWord
from app.services.ai.ocr_interface import OcrServiceInterface

logger = logging.getLogger(__name__)

# Resource limits to avoid processing unreasonably large images
MAX_IMAGE_DIMENSION = 2000  # pixels, max width or height
OCR_TIMEOUT_SECONDS = 30
LOW_CONFIDENCE_THRESHOLD = 40  # below this, warn about low confidence

# Tesseract returns -1 for words it cannot assign a confidence to
INVALID_CONFIDENCE = -1


class TesseractOcrService(OcrServiceInterface):
    """Tesseract-based OCR service implementation.

    Requires the tesseract-ocr system binary and poppler-utils to be installed.
    """

    def __init__(self) -> None:
        self._available = self._check_availability()

    def _check_availability(self) -> bool:
        try:
            pytesseract.get_tesseract_version()
            return True
        except Exception:
            return False

    def is_available(self) -> bool:
        return self._available

    def ocr_image(self, *, image_bytes: bytes, image_format: str = "PNG") -> OcrResult:
        if not self._available:
            return OcrResult(
                success=False,
                error="OCR engine (tesseract) is not available",
                warnings=["Install tesseract-ocr system package to enable scanned PDF support"],
            )

        try:
            image = Image.open(io.BytesIO(image_bytes))
        except (UnidentifiedImageError, ValueError, OSError) as exc:
            return OcrResult(
                success=False,
                error=f"Unable to open image: {exc}",
            )

        try:
            image = self._normalize_image(image)
        except Exception as exc:
            return OcrResult(
                success=False,
                error=f"Image normalization failed: {exc}",
            )

        try:
            text = pytesseract.image_to_string(image, timeout=OCR_TIMEOUT_SECONDS)
        except Exception as exc:
            return OcrResult(
                success=False,
                error=f"OCR recognition failed: {exc}",
            )

        # Get word-level data via image_to_data
        words: list[OcrWord] = []
        average_confidence: float | None = None

        try:
            data = pytesseract.image_to_data(
                image, output_type=pytesseract.Output.DICT, timeout=OCR_TIMEOUT_SECONDS
            )
            confidences: list[float] = []
            for i in range(len(data.get("text", []))):
                word_text = (data["text"][i] or "").strip()
                if not word_text:
                    continue
                raw_conf = data["conf"][i]
                # Tesseract returns -1 for words it cannot assign confidence to
                if isinstance(raw_conf, (int, float)) and raw_conf > INVALID_CONFIDENCE:
                    confidence = float(raw_conf)
                    confidences.append(confidence)
                else:
                    confidence = INVALID_CONFIDENCE
                words.append(
                    OcrWord(
                        id=uuid.uuid4(),
                        text=word_text,
                        confidence=confidence,
                        left=int(data["left"][i]),
                        top=int(data["top"][i]),
                        width=int(data["width"][i]),
                        height=int(data["height"][i]),
                    )
                )
            if confidences:
                average_confidence = sum(confidences) / len(confidences)
        except Exception:
            logger.debug("Could not retrieve OCR word-level data", exc_info=True)

        warnings: list[str] = []

        if not text.strip():
            warnings.append("OCR returned no text from the page image")
        elif average_confidence is not None and average_confidence < LOW_CONFIDENCE_THRESHOLD:
            warnings.append(
                f"OCR confidence below threshold ({average_confidence:.1f} < {LOW_CONFIDENCE_THRESHOLD})"
            )

        return OcrResult(
            success=True,
            text=text.strip(),
            confidence=average_confidence,
            warnings=warnings,
            words=words,
        )

    def _normalize_image(self, image: Image.Image) -> Image.Image:
        """Convert to RGB and downscale if too large, returning a new image."""
        if image.mode not in ("RGB", "L"):
            image = image.convert("RGB")

        width, height = image.size
        if width > MAX_IMAGE_DIMENSION or height > MAX_IMAGE_DIMENSION:
            scale = min(MAX_IMAGE_DIMENSION / width, MAX_IMAGE_DIMENSION / height)
            new_size = (int(width * scale), int(height * scale))
            image = image.resize(new_size, Image.Resampling.LANCZOS)

        return image
