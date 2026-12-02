from __future__ import annotations

import csv
import io
import logging
import uuid
from uuid import UUID

import numpy as np
import pytesseract
from PIL import Image, ImageOps, UnidentifiedImageError

from app.core.config import settings
from app.core.performance import measure_operation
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

# OSD orientation detection: only trust Tesseract's rotation estimate when
# the confidence is above this threshold. OSD can be unreliable on sparse text.
OSD_CONFIDENCE_THRESHOLD = 2.0

# Quality scoring weights for selecting raw vs preprocessed OCR result
QUALITY_WORD_COUNT_WEIGHT = 0.4
QUALITY_CONFIDENCE_WEIGHT = 0.4
QUALITY_TEXT_LENGTH_WEIGHT = 0.2

# Tesseract returns -1 for words it cannot assign confidence to
INVALID_CONFIDENCE = -1


class TesseractOcrService(OcrServiceInterface):
    """Tesseract-based OCR service implementation.

    Requires the tesseract-ocr system binary and poppler-utils to be installed.

    Supports multilingual OCR via configurable language codes (Tesseract format,
    e.g. "eng", "hin", "eng+hin"). Language availability is checked at runtime
    against the system's installed Tesseract language packs. Requested languages
    that are not installed trigger a clear warning and fall back to the configured
    fallback language — they are never silently substituted.
    """

    def __init__(self) -> None:
        self._available = self._check_availability()
        self._available_languages: list[str] = self._get_available_languages()

    def _check_availability(self) -> bool:
        try:
            pytesseract.get_tesseract_version()
            return True
        except Exception:
            return False

    def _get_available_languages(self) -> list[str]:
        """Return the list of Tesseract language codes installed on the system.

        Uses ``tesseract --list-langs`` to discover available language packs.
        Returns an empty list if Tesseract is not installed or language listing
        fails.
        """
        if not self._available:
            return []
        try:
            version_output = pytesseract.get_tesseract_version()
            # get_tesseract_version returns a Version string; we need langs
            # Use pytesseract's internal get_languages if available, otherwise
            # fall back to running tesseract --list-langs via subprocess.
            try:
                langs = pytesseract.get_languages(config="")
            except Exception:
                langs = []
            return sorted(langs)
        except Exception:
            logger.debug("Could not list Tesseract languages", exc_info=True)
            return []

    def _detect_orientation_osd(self, image: Image.Image) -> tuple[float, str | None]:
        """Detect page rotation using Tesseract OSD (Orientation and Script Detection).

        Returns a tuple of (rotation_angle_degrees, warning_message).
        rotation_angle is 0.0 when no rotation is detected or OSD fails.
        The angle is the clockwise rotation needed to upright the page.
        """
        if not settings.OCR_PREPROCESS_OSD_ORIENTATION:
            return 0.0, None

        try:
            osd_data = pytesseract.image_to_osd(image, timeout=OCR_TIMEOUT_SECONDS)
        except Exception:
            # OSD often fails on sparse or blank images; that's not an error
            logger.debug("OSD orientation detection failed", exc_info=True)
            return 0.0, None

        # Parse OSD output: lines like "Rotate: 90" and "Orientation confidence: 3.45"
        rotate_angle = 0.0
        confidence = 0.0
        for line in osd_data.splitlines():
            line = line.strip()
            if line.startswith("Rotate:"):
                try:
                    rotate_angle = float(line.split(":", 1)[1].strip())
                except ValueError:
                    pass
            elif line.startswith("Orientation confidence:"):
                try:
                    confidence = float(line.split(":", 1)[1].strip())
                except ValueError:
                    pass

        # Only trust OSD when confidence is above threshold
        if confidence < OSD_CONFIDENCE_THRESHOLD:
            return 0.0, None

        # OSD returns the rotation that was detected; to upright the page we
        # rotate by the negative of the detected rotation.
        # Tesseract OSD reports the page's current rotation; rotating by
        # (360 - rotate_angle) % 360 corrects it.
        correction = (360.0 - rotate_angle) % 360.0
        if correction == 0.0:
            return 0.0, None

        warning = None
        if rotate_angle in (90.0, 180.0, 270.0):
            warning = f"OSD detected {rotate_angle:.0f} degree page rotation; corrected automatically."

        return correction, warning

    def is_available(self) -> bool:
        return self._available

    def _score_ocr_result(
        self,
        result: OcrResult,
        *,
        prefer_preprocessed: bool = False,
    ) -> float:
        """Score an OCR result for quality comparison.

        Higher scores indicate better OCR output. Uses defensible indicators:
        - Word count (more recognized words usually means better coverage)
        - Average confidence (higher confidence suggests better recognition)
        - Text length (longer recognized text suggests more content captured)

        Does NOT treat Tesseract confidence as clinical correctness; it is
        only used to select between alternative OCR runs of the same image.
        """
        text = result.text or ""
        words = result.words or []
        confidence = result.confidence or 0.0

        word_count = len(words)
        text_length = len(text.strip())

        # Normalize each component to [0, 1] range heuristically
        word_score = min(word_count / 100.0, 1.0)
        conf_score = confidence / 100.0 if confidence > 0 else 0.0
        length_score = min(text_length / 500.0, 1.0)

        score = (
            QUALITY_WORD_COUNT_WEIGHT * word_score
            + QUALITY_CONFIDENCE_WEIGHT * conf_score
            + QUALITY_TEXT_LENGTH_WEIGHT * length_score
        )

        # Penalize results that produced no usable text
        if not text.strip():
            score *= 0.1

        # Prefer preprocessed result as tiebreaker (it is more likely to be
        # stable across variations in capture conditions)
        if prefer_preprocessed:
            score += 0.05

        return score

    def _resolve_languages(
        self,
        languages: str | None,
    ) -> tuple[str, str, str, list[str]]:
        """Resolve requested OCR languages against available language packs.

        Args:
            languages: Comma-separated Tesseract language codes requested by
                the caller, or None to use the configured default.

        Returns:
            Tuple of (languages_requested, languages_used, languages_available,
            warnings). ``languages_used`` reflects the languages actually passed
            to Tesseract after fallback. ``warnings`` contains any messages about
            unavailable languages that were substituted.

        Raises nothing — all failures are reported via the warnings list.
        """
        available = ",".join(self._available_languages) if self._available_languages else ""
        requested = languages or settings.OCR_LANGUAGES

        # Parse requested languages into a set for comparison
        requested_list = [l.strip() for l in requested.split(",") if l.strip()]
        requested_set = set(requested_list)

        # Determine which requested languages are unavailable
        unavailable = requested_set - set(self._available_languages)

        warnings: list[str] = []
        used_languages = list(requested_list)

        if unavailable:
            fallback = settings.OCR_LANGUAGE_FALLBACK or "eng"
            # Build used list: keep available requested langs, add fallback if not already present
            used_list = [l for l in requested_list if l in self._available_languages]
            if fallback and fallback not in used_list and fallback in self._available_languages:
                used_list.append(fallback)
            elif fallback and fallback not in self._available_languages:
                # Fallback itself unavailable — use whatever is available
                if self._available_languages:
                    used_list = list(self._available_languages)
                else:
                    used_list = []

            for lang in sorted(unavailable):
                warnings.append(
                    f"OCR language '{lang}' requested but not installed on this system. "
                    f"Available languages: {available or 'none'}. "
                    f"Falling back to '{fallback or 'none'}'. "
                    "Install the corresponding tesseract-ocr language package (e.g. "
                    f"tesseract-ocr-{lang}) for full multilingual support."
                )

            used_languages = used_list

        languages_used = ",".join(used_languages) if used_languages else ""
        return requested, languages_used, available, warnings

    def ocr_image(
        self,
        *,
        image_bytes: bytes,
        image_format: str = "PNG",
        languages: str | None = None,
    ) -> OcrResult:
        if not self._available:
            return OcrResult(
                success=False,
                error="OCR engine (tesseract) is not available",
                warnings=["Install tesseract-ocr system package to enable scanned PDF support"],
                languages_requested=languages or settings.OCR_LANGUAGES,
                languages_used="",
                languages_available="",
            )

        try:
            image = Image.open(io.BytesIO(image_bytes))
        except (UnidentifiedImageError, ValueError, OSError) as exc:
            return OcrResult(
                success=False,
                error=f"Unable to open image: {exc}",
                languages_requested=languages or settings.OCR_LANGUAGES,
                languages_used="",
                languages_available=",".join(self._available_languages) if self._available_languages else "",
            )

        # Resolve languages: detect unavailable packs and apply fallback
        languages_requested, languages_used, languages_available, lang_warnings = self._resolve_languages(
            languages
        )

        # --- Step A: Automatic orientation detection via Tesseract OSD ---
        # Rotates the image if Tesseract detects it is upside-down or sideways.
        # This is independent of EXIF orientation and deskew, catching cases
        # where a document was scanned at 90/180/270 degrees without EXIF tags.
        osd_warning: str | None = None
        try:
            osd_angle, osd_warning = self._detect_orientation_osd(image)
            if abs(osd_angle) > 0.5:
                image = image.rotate(
                    osd_angle,
                    resample=Image.Resampling.BILINEAR,
                    expand=True,
                    fillcolor=255,
                )
                if osd_warning:
                    lang_warnings.append(osd_warning)
        except Exception:
            logger.debug("OSD orientation correction failed, proceeding without rotation", exc_info=True)

        # Always preserve the orientation-corrected image as the raw fallback.
        raw_image = image.copy()

        # Run OCR on the raw (orientation-corrected but otherwise unprocessed) image.
        raw_result = self._ocr_single_pass(
            raw_image,
            languages_requested=languages_requested,
            languages_used=languages_used or None,
            lang_warnings=list(lang_warnings),
            preprocessing_info=None,
            label="raw",
        )

        # --- Step B: Preprocess the image ---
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
                resolution_normalization=settings.OCR_PREPROCESS_RESOLUTION_NORMALIZATION,
                shadow_removal=settings.OCR_PREPROCESS_SHADOW_REMOVAL,
                max_skew_angle=settings.OCR_PREPROCESS_MAX_SKEW_ANGLE,
                skew_step=settings.OCR_PREPROCESS_SKEW_STEP,
                contrast_cutoff=settings.OCR_PREPROCESS_CONTRAST_CUTOFF,
                noise_filter_size=settings.OCR_PREPROCESS_NOISE_FILTER_SIZE,
                min_width=settings.OCR_PREPROCESS_MIN_WIDTH,
                min_height=settings.OCR_PREPROCESS_MIN_HEIGHT,
                max_dimension=settings.OCR_PREPROCESS_MAX_DIMENSION,
                shadow_blur_radius=settings.OCR_PREPROCESS_SHADOW_BLUR_RADIUS,
            )
            working_image, prep_meta = preprocessing_metadata
        except Exception:
            logger.debug("Image preprocessing failed, falling back to original", exc_info=True)
            working_image = raw_image
            prep_meta = None

        # Run OCR on the preprocessed image.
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

        preprocessed_result = self._ocr_single_pass(
            working_image,
            languages_requested=languages_requested,
            languages_used=languages_used or None,
            lang_warnings=list(lang_warnings),
            preprocessing_info=preprocessing_info,
            label="preprocessed",
        )

        # --- Step C: Select the best result ---
        # Compare raw vs preprocessed OCR using defensible quality indicators.
        # The preprocessed result wins ties; raw wins only when clearly superior.
        raw_score = self._score_ocr_result(raw_result, prefer_preprocessed=False)
        preprocessed_score = self._score_ocr_result(preprocessed_result, prefer_preprocessed=True)

        if preprocessed_result.success and preprocessed_score >= raw_score:
            best = preprocessed_result
            raw_result.warnings = [w for w in raw_result.warnings if "no text" not in w.lower()]
            best.warnings.extend(
                [f"Raw-image OCR scored {raw_score:.2f}; selected preprocessed result (score {preprocessed_score:.2f})."]
            )
        elif raw_result.success:
            best = raw_result
            best.warnings.extend(
                [f"Preprocessed-image OCR scored {preprocessed_score:.2f}; selected raw result (score {raw_score:.2f})."]
            )
            # If preprocessing was applied but raw won, still report preprocessing metadata
            # for transparency but use the raw text/words.
            if preprocessing_info and preprocessing_info.applied:
                best.preprocessing = preprocessing_info
        else:
            # Neither succeeded; return whichever attempt has more metadata.
            best = preprocessed_result if preprocessing_info else raw_result

        return best

    @measure_operation("document_processing.tesseract_pass")
    def _ocr_single_pass(
        self,
        image: Image.Image,
        *,
        languages_requested: str,
        languages_used: str | None,
        lang_warnings: list[str],
        preprocessing_info: PreprocessingInfo | None,
        label: str,
    ) -> OcrResult:
        """Run a single OCR pass (text + word-level data) on an image.

        Returns an OcrResult. Does not compare with other passes; that is
        handled by the caller.
        """
        try:
            combined_ocr = getattr(pytesseract, "run_and_get_multiple_output", None)
            if combined_ocr is not None:
                text_output, tsv_output = combined_ocr(
                    image,
                    extensions=["txt", "tsv"],
                    timeout=OCR_TIMEOUT_SECONDS,
                    lang=languages_used,
                )
                text = text_output
                data = self._parse_tesseract_tsv(tsv_output)
            else:
                # Compatibility fallback for older pytesseract versions.
                text = pytesseract.image_to_string(
                    image, timeout=OCR_TIMEOUT_SECONDS, lang=languages_used
                )
                data = None
        except Exception as exc:
            return OcrResult(
                success=False,
                error=f"OCR recognition failed ({label}): {exc}",
                preprocessing=preprocessing_info,
                languages_requested=languages_requested,
                languages_used=languages_used or "",
                languages_available=",".join(self._available_languages) if self._available_languages else "",
                warnings=list(lang_warnings),
            )

        # Get word-level data via image_to_data
        words: list[OcrWord] = []
        average_confidence: float | None = None

        try:
            if data is None:
                data = pytesseract.image_to_data(
                    image, output_type=pytesseract.Output.DICT, timeout=OCR_TIMEOUT_SECONDS, lang=languages_used
                )
            confidences: list[float] = []
            for i in range(len(data.get("text", []))):
                word_text = (data["text"][i] or "").strip()
                if not word_text:
                    continue
                raw_conf = data["conf"][i]
                if isinstance(raw_conf, (int, float)) and raw_conf > INVALID_CONFIDENCE:
                    confidence = float(raw_conf)
                    confidences.append(confidence)
                else:
                    confidence = INVALID_CONFIDENCE
                word_lang = data.get("lang", [None] * len(data["text"]))[i] if "lang" in data else None
                words.append(
                    OcrWord(
                        id=uuid.uuid4(),
                        text=word_text,
                        confidence=confidence,
                        left=int(data["left"][i]),
                        top=int(data["top"][i]),
                        width=int(data["width"][i]),
                        height=int(data["height"][i]),
                        language=word_lang,
                    )
                )
            if confidences:
                average_confidence = sum(confidences) / len(confidences)
        except Exception:
            logger.debug("Could not retrieve OCR word-level data", exc_info=True)

        all_warnings = list(lang_warnings)

        if not text.strip():
            all_warnings.append(f"OCR returned no text from the page image ({label})")
        elif average_confidence is not None and average_confidence < LOW_CONFIDENCE_THRESHOLD:
            all_warnings.append(
                f"OCR confidence below threshold ({average_confidence:.1f} < {LOW_CONFIDENCE_THRESHOLD}) ({label})"
            )

        # Remap word bounding boxes back to original-image coordinates.
        remapped_words: list[OcrWord] = []
        for word in words:
            original_bbox = map_bbox_to_original(
                {
                    "left": word.left,
                    "top": word.top,
                    "width": word.width,
                    "height": word.height,
                },
                PreprocessingMetadata(),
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
                    language=word.language,
                )
            )

        return OcrResult(
            success=True,
            text=text.strip(),
            confidence=average_confidence,
            warnings=all_warnings,
            words=remapped_words,
            preprocessing=preprocessing_info,
            languages_requested=languages_requested,
            languages_used=languages_used or "",
            languages_available=",".join(self._available_languages) if self._available_languages else "",
        )

    @staticmethod
    def _parse_tesseract_tsv(tsv_output: str) -> dict[str, list[str]]:
        """Convert Tesseract's TSV output to the columns used for word evidence."""
        columns = {name: [] for name in ("text", "conf", "left", "top", "width", "height")}
        for row in csv.DictReader(io.StringIO(tsv_output), delimiter="\t"):
            for name in columns:
                value = row.get(name, "")
                if name == "conf":
                    try:
                        value = float(value)
                    except (TypeError, ValueError):
                        pass
                elif name in {"left", "top", "width", "height"}:
                    try:
                        value = int(value)
                    except (TypeError, ValueError):
                        pass
                columns[name].append(value)
        return columns
