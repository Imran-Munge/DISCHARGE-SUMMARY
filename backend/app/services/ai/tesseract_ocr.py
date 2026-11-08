from __future__ import annotations

import io
import logging
import uuid
from uuid import UUID

import pytesseract
from PIL import Image, UnidentifiedImageError

from app.core.config import settings
from app.services.ai.image_preprocessing import (
    PreprocessingMetadata,
    map_bbox_to_original,
    preprocess_image,
)
from app.services.ai.ocr_contracts import OcrResult, OcrWord, PreprocessingInfo
from app.services.ai.ocr_interface import OcrServiceInterface

logger = logging.getLogger(__name__)

# Resource limits to avoid processing unreasonably large images
MAX_IMAGE_DIMENSION = 2000  # pixels, max width or height
OCR_TIMEOUT_SECONDS = 30
LOW_CONFIDENCE_THRESHOLD = 40  # below this, warn about low confidence

# Tesseract returns -1 for words it cannot assign confidence to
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

        # Always preserve the original image as a fallback.
        original_image = image.copy()

        # Apply conservative image preprocessing to a working copy.
        # If preprocessing fails at any point, fall back to the original image.
        preprocessing_metadata = None
        try:
            preprocessing_metadata = preprocess_image(
                image,
                enabled=settings.OCR_PREPROCESSING_ENABLED,
                grayscale=settings.OCR_PREPROCESS_GRAYSCALE,
                contrast=settings.OCR_PREPROCESS_CONTRAST,
                noise_reduction=settings.OCR_PREPROCESS_NOISE_REDUCTION,
                deskew=settings.OCR_PREPROCESS_DESKEW,
                threshold=settings.OCR_PREPROCESS_THRESHOLD,
                max_skew_angle=settings.OCR_PREPROCESS_MAX_SKEW_ANGLE,
                skew_step=settings.OCR_PREPROCESS_SKEW_STEP,
                contrast_cutoff=settings.OCR_PREPROCESS_CONTRAST_CUTOFF,
                noise_filter_size=settings.OCR_PREPROCESS_NOISE_FILTER_SIZE,
            )
            working_image, prep_meta = preprocessing_metadata
        except Exception:
            logger.debug("Image preprocessing failed, falling back to original", exc_info=True)
            working_image = original_image
            prep_meta = None

        # Convert preprocessing metadata to Pydantic model for the result
        preprocessing_info = None
        if prep_meta is not None:
            preprocessing_info = PreprocessingInfo(
                applied=prep_meta.applied,
                steps=prep_meta.steps,
                original_size=list(prep_meta.original_size) if prep_meta.original_size else None,
                preprocessed_size=list(prep_meta.preprocessed_size) if prep_meta.preprocessed_size else None,
                scale_factor=prep_meta.scale_factor,
                rotation_angle=prep_meta.rotation_angle,
                offset_x=prep_meta.offset_x,
                offset_y=prep_meta.offset_y,
            )

        try:
            text = pytesseract.image_to_string(working_image, timeout=OCR_TIMEOUT_SECONDS)
        except Exception as exc:
            return OcrResult(
                success=False,
                error=f"OCR recognition failed: {exc}",
                preprocessing=preprocessing_info,
            )

        # Get word-level data via image_to_data
        words: list[OcrWord] = []
        average_confidence: float | None = None

        try:
            data = pytesseract.image_to_data(
                working_image, output_type=pytesseract.Output.DICT, timeout=OCR_TIMEOUT_SECONDS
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

        # Remap word bounding boxes from preprocessed image coordinates
        # back to original-image coordinates for evidence traceability.
        remapped_words: list[OcrWord] = []
        for word in words:
            original_bbox = map_bbox_to_original(
                {
                    "left": word.left,
                    "top": word.top,
                    "width": word.width,
                    "height": word.height,
                },
                prep_meta if prep_meta is not None else PreprocessingMetadata(),
            )
            remapped_words.append(
                OcrWord(
                    id=word.id,
                    text=word.text,
                    confidence=word.confidence,
                    left=original_bbox["left"],
                    top=original_bbox["top"],
                    width=original_bbox["width"],
                    height=original_bbox["height"],
                )
            )

        return OcrResult(
            success=True,
            text=text.strip(),
            confidence=average_confidence,
            warnings=warnings,
            words=remapped_words,
            preprocessing=preprocessing_info,
        )
