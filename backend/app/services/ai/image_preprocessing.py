from __future__ import annotations

import logging
import math
from typing import Any

from PIL import Image, ImageChops, ImageEnhance, ImageFilter, ImageOps

from app.core.config import settings
from app.core.performance import measure_operation

logger = logging.getLogger(__name__)

# Conservative limits to avoid destroying small medical text
MAX_DESKEW_ANGLE = 5.0  # degrees - only correct slight skew
MIN_SKEW_ANGLE = 0.5  # degrees - ignore negligible skew
NOISE_FILTER_SIZE = 3  # pixels - small filter to preserve fine details like decimal points

# Resolution limits
MIN_OCR_WIDTH = 1600   # upscale images narrower than this
MIN_OCR_HEIGHT = 1200  # upscale images shorter than this
MAX_OCR_DIMENSION = 2000  # downscale images wider/taller than this
SHADOW_BLUR_RADIUS = 35  # blur radius for shadow/background estimation


class PreprocessingMetadata:
    """Metadata about image preprocessing transformations applied.

    Tracks whether image dimensions or coordinate systems changed so that
    consumers can map OCR bounding boxes back to the original image if needed.
    """

    def __init__(self) -> None:
        self.applied: bool = False
        self.steps: list[str] = []
        self.original_size: tuple[int, int] | None = None
        self.preprocessed_size: tuple[int, int] | None = None
        self.scale_factor: float = 1.0
        self.rotation_angle: float = 0.0
        self.offset_x: int = 0
        self.offset_y: int = 0

    def to_dict(self) -> dict[str, Any]:
        return {
            "applied": self.applied,
            "steps": self.steps,
            "original_size": self.original_size,
            "preprocessed_size": self.preprocessed_size,
            "scale_factor": self.scale_factor,
            "rotation_angle": self.rotation_angle,
            "offset_x": self.offset_x,
            "offset_y": self.offset_y,
        }


@measure_operation("document_processing.image_preprocessing")
def preprocess_image(
    image: Image.Image,
    *,
    enabled: bool = True,
    grayscale: bool = True,
    contrast: bool = True,
    noise_reduction: bool = True,
    deskew: bool = True,
    threshold: bool = True,
    resolution_normalization: bool = True,
    shadow_removal: bool = True,
    max_skew_angle: float = MAX_DESKEW_ANGLE,
    skew_step: float = 0.5,
    contrast_cutoff: float = 1.0,
    noise_filter_size: int = NOISE_FILTER_SIZE,
    min_width: int = MIN_OCR_WIDTH,
    min_height: int = MIN_OCR_HEIGHT,
    max_dimension: int = MAX_OCR_DIMENSION,
    shadow_blur_radius: int = SHADOW_BLUR_RADIUS,
) -> tuple[Image.Image, PreprocessingMetadata]:
    """Apply conservative image preprocessing to improve OCR accuracy.

    Always works on a copy of the input image; the original is never modified.
    If any step fails, falls back to the previous working image state.
    Returns (processed_image, metadata) where metadata tracks all transformations.

    Preprocessing steps (applied in order):
    1. EXIF orientation correction - respects camera orientation tags
    2. Large image downscaling - caps memory/CPU use for very large uploads
    3. Resolution normalization - upscales small images so small text is legible
    4. Grayscale conversion - simplifies image for OCR
    5. Shadow / uneven illumination removal - normalizes lighting across the page
    6. Contrast enhancement - improves text visibility on poor scans
    7. Noise reduction - small median filter to remove speckles
    8. Deskew - corrects slight rotation from scanning
    9. Adaptive thresholding - converts to binary for better text separation

    Conservative defaults avoid destroying small text, decimal points,
    or medication dosages.
    """
    metadata = PreprocessingMetadata()

    if not enabled:
        metadata.applied = False
        metadata.original_size = image.size
        metadata.preprocessed_size = image.size
        return image, metadata

    metadata.original_size = image.size

    # Always work on a copy; never modify the caller's image
    working = image.copy()

    # Step 1: EXIF orientation correction (may change dimensions)
    try:
        exif = image.getexif()
        orientation = exif.get(274)  # EXIF tag 274 = Orientation
        exif_rotation_angle = 0.0
        if orientation == 3:
            exif_rotation_angle = 180.0
        elif orientation == 6:
            exif_rotation_angle = 90.0
        elif orientation == 8:
            exif_rotation_angle = 270.0

        working = ImageOps.exif_transpose(working)
        if exif_rotation_angle != 0.0:
            metadata.steps.append("exif_orientation")
            metadata.rotation_angle = exif_rotation_angle
            ow, oh = image.size
            nw, nh = working.size
            if exif_rotation_angle in (90.0, 270.0):
                cx_orig = ow / 2.0
                cy_orig = oh / 2.0
                if exif_rotation_angle == 90.0:
                    metadata.offset_x = int(cy_orig - nw / 2.0)
                    metadata.offset_y = int((ow - 1 - cx_orig) - nh / 2.0)
                elif exif_rotation_angle == 270.0:
                    metadata.offset_x = int(cy_orig - nw / 2.0)
                    metadata.offset_y = int(cx_orig - nh / 2.0)
            elif exif_rotation_angle == 180.0:
                metadata.offset_x = 0
                metadata.offset_y = 0
    except Exception:
        logger.debug("EXIF orientation correction failed", exc_info=True)

    # Step 2: Large image downscaling (before resolution normalization, so
    # we don't upscale then immediately downscale)
    if max_dimension and max_dimension > 0:
        try:
            w, h = working.size
            if max(w, h) > max_dimension:
                scale = max_dimension / float(max(w, h))
                new_size = (int(w * scale), int(h * scale))
                working = working.resize(new_size, Image.Resampling.LANCZOS)
                metadata.steps.append(f"downscale_{scale:.3f}")
                metadata.scale_factor = scale
        except Exception:
            logger.debug("Large image downscaling failed", exc_info=True)

    # Step 3: Resolution normalization (upscale small images)
    if resolution_normalization:
        try:
            w, h = working.size
            scale = 1.0
            if w < min_width:
                scale = max(scale, min_width / float(w))
            if h < min_height:
                scale = max(scale, min_height / float(h))
            if scale > 1.0:
                new_size = (int(w * scale), int(h * scale))
                working = working.resize(new_size, Image.Resampling.LANCZOS)
                metadata.steps.append(f"upscale_{scale:.2f}")
                metadata.scale_factor = scale if metadata.scale_factor == 1.0 else metadata.scale_factor * scale
        except Exception:
            logger.debug("Resolution normalization failed", exc_info=True)

    # Step 4: Grayscale (dimension-preserving)
    if grayscale:
        try:
            working = ImageOps.grayscale(working)
            metadata.steps.append("grayscale")
        except Exception:
            logger.debug("Grayscale conversion failed", exc_info=True)

    # Step 5: Shadow / uneven illumination removal (dimension-preserving)
    if shadow_removal:
        try:
            working = _remove_shadows(working, blur_radius=shadow_blur_radius)
            metadata.steps.append("shadow_removal")
        except Exception:
            logger.debug("Shadow removal failed", exc_info=True)

    # Step 6: Contrast enhancement (dimension-preserving)
    if contrast:
        try:
            working = ImageOps.autocontrast(working, cutoff=contrast_cutoff)
            metadata.steps.append("contrast")
        except Exception:
            logger.debug("Contrast enhancement failed", exc_info=True)

    # Step 7: Noise reduction (dimension-preserving, small filter to preserve fine details)
    if noise_reduction:
        try:
            filter_size = max(3, min(5, noise_filter_size))
            working = working.filter(ImageFilter.MedianFilter(size=filter_size))
            metadata.steps.append("noise_reduction")
        except Exception:
            logger.debug("Noise reduction failed", exc_info=True)

    # Step 8: Deskew (may change dimensions - track for bounding box mapping)
    if deskew:
        try:
            skew_angle = _detect_skew_angle(working, max_angle=max_skew_angle, step=skew_step)
            if abs(skew_angle) >= MIN_SKEW_ANGLE:
                working = _rotate_image(working, skew_angle)
                if metadata.rotation_angle == 0.0:
                    metadata.rotation_angle = skew_angle
                metadata.steps.append(f"deskew_{skew_angle:.1f}")
        except Exception:
            logger.debug("Deskew failed", exc_info=True)

    # Step 9: Adaptive thresholding (dimension-preserving, conservative)
    if threshold:
        try:
            working = _adaptive_threshold(working)
            metadata.steps.append("threshold")
        except Exception:
            logger.debug("Adaptive thresholding failed", exc_info=True)

    metadata.preprocessed_size = working.size
    if metadata.original_size and metadata.preprocessed_size:
        ow, oh = metadata.original_size
        nw, nh = metadata.preprocessed_size
        metadata.scale_factor = min(nw / ow, nh / oh) if ow and oh else 1.0

    metadata.applied = len(metadata.steps) > 0
    return working, metadata


def _detect_skew_angle(
    image: Image.Image,
    *,
    max_angle: float = MAX_DESKEW_ANGLE,
    step: float = 0.5,
) -> float:
    """Detect skew angle using vertical projection profile.

    Returns the angle in degrees that best aligns text lines horizontally.
    Only considers small angles (±max_angle) to avoid over-correction.
    """
    # Work on grayscale image
    if image.mode != "L":
        gray = ImageOps.grayscale(image)
    else:
        gray = image

    width, height = gray.size
    if width < 10 or height < 10:
        return 0.0

    # Invert: text becomes white (255), background black (0)
    inverted = ImageOps.invert(gray)

    best_angle = 0.0
    best_variance = -1.0

    # Test angles from -max_angle to +max_angle
    angle = -max_angle
    while angle <= max_angle:
        if abs(angle) < MIN_SKEW_ANGLE and angle != 0.0:
            angle += step
            continue

        rotated = inverted.rotate(angle, resample=Image.Resampling.BILINEAR, expand=False)
        # Compute vertical projection (row sums)
        pixels = list(rotated.getdata())
        row_sums = [0] * height
        for y in range(height):
            row_start = y * width
            row_sums[y] = sum(pixels[row_start : row_start + width])

        # Variance of row sums indicates how well text lines align
        mean = sum(row_sums) / len(row_sums)
        variance = sum((s - mean) ** 2 for s in row_sums) / len(row_sums)

        if variance > best_variance:
            best_variance = variance
            best_angle = angle

        angle += step

    return best_angle


def _rotate_image(image: Image.Image, angle: float) -> Image.Image:
    """Rotate image by angle degrees, expanding canvas to fit."""
    return image.rotate(
        angle,
        resample=Image.Resampling.BILINEAR,
        expand=True,
        fillcolor=255,  # white background for rotated areas
    )


def _adaptive_threshold(image: Image.Image) -> Image.Image:
    """Apply conservative adaptive thresholding.

    Uses a local mean-based threshold computed from image statistics.
    Conservative: only thresholds pixels that are clearly background or
    foreground, leaving ambiguous pixels as mid-gray to preserve
    small text details like decimal points.
    """
    if image.mode != "L":
        image = ImageOps.grayscale(image)

    width, height = image.size
    pixels = list(image.getdata())

    # Compute global mean as base threshold
    mean_val = sum(pixels) / len(pixels) if pixels else 128

    # Conservative threshold: background is near-white, text is near-black
    # Use a band around the mean to avoid destroying fine details
    low_threshold = max(0, int(mean_val * 0.4))
    high_threshold = min(255, int(mean_val * 1.6))

    thresholded = []
    for p in pixels:
        if p < low_threshold:
            thresholded.append(0)  # black (text)
        elif p > high_threshold:
            thresholded.append(255)  # white (background)
        else:
            thresholded.append(p)  # preserve mid-gray (fine details)

    result = Image.new("L", (width, height))
    result.putdata(thresholded)
    return result


def _remove_shadows(image: Image.Image, *, blur_radius: int = SHADOW_BLUR_RADIUS) -> Image.Image:
    """Remove shadows and uneven illumination from a grayscale image.

    Estimates the slowly-varying background illumination by blurring the
    image heavily, then divides the original by that background to flatten
    lighting variations. This helps phone photographs of documents where
    shadows or uneven lighting can obscure text.

    The original image is never modified; a new image is returned.
    """
    if image.mode != "L":
        image = ImageOps.grayscale(image)

    # Estimate background illumination with a heavy blur
    background = image.filter(ImageFilter.GaussianBlur(radius=blur_radius))

    # Use numpy for pixel-wise division: normalized = original / background * 255
    import numpy as np

    orig_arr = np.asarray(image, dtype=np.float32)
    bg_arr = np.asarray(background, dtype=np.float32)
    # Avoid division by zero; add small epsilon
    bg_arr = np.maximum(bg_arr, 1.0)

    normalized = (orig_arr / bg_arr) * 255.0
    normalized = np.clip(normalized, 0, 255).astype(np.uint8)

    return Image.fromarray(normalized, mode="L")


def map_bbox_to_original(
    bbox: dict[str, int],
    metadata: PreprocessingMetadata,
) -> dict[str, int]:
    """Map a bounding box from preprocessed image coordinates back to
    original image coordinates using the recorded transformation metadata.

    Only applies inverse transform for scale and rotation. Offset is
    applied if EXIF orientation changed the canvas.
    """
    if not metadata.applied:
        return dict(bbox)

    # Get original dimensions for clamping
    orig_w, orig_h = metadata.original_size if metadata.original_size else (None, None)

    left = bbox["left"]
    top = bbox["top"]
    width = bbox["width"]
    height = bbox["height"]

    # Apply EXIF offset (undo the displacement from orientation rotation)
    if metadata.offset_x != 0 or metadata.offset_y != 0:
        left -= metadata.offset_x
        top -= metadata.offset_y

    # Inverse scale
    if metadata.scale_factor != 1.0:
        left = int(left / metadata.scale_factor)
        top = int(top / metadata.scale_factor)
        width = int(width / metadata.scale_factor)
        height = int(height / metadata.scale_factor)

    # Inverse rotation (approximate for small angles; exact for 90/180/270)
    if metadata.rotation_angle != 0.0:
        angle_rad = math.radians(-metadata.rotation_angle)
        cos_a = math.cos(angle_rad)
        sin_a = math.sin(angle_rad)
        cx = metadata.preprocessed_size[0] / 2 if metadata.preprocessed_size else left + width / 2
        cy = metadata.preprocessed_size[1] / 2 if metadata.preprocessed_size else top + height / 2

        # Rotate center point back
        rel_x = left + width / 2 - cx
        rel_y = top + height / 2 - cy
        new_rel_x = rel_x * cos_a - rel_y * sin_a
        new_rel_y = rel_x * sin_a + rel_y * cos_a

        left = int(cx + new_rel_x - width / 2)
        top = int(cy + new_rel_y - height / 2)

    # Clamp to valid range
    left = max(0, left)
    top = max(0, top)
    width = max(1, width)
    height = max(1, height)

    # Clamp to original image dimensions if known
    if orig_w is not None and orig_h is not None:
        if left + width > orig_w:
            width = max(1, orig_w - left)
        if top + height > orig_h:
            height = max(1, orig_h - top)

    return {
        "left": left,
        "top": top,
        "width": width,
        "height": height,
    }
