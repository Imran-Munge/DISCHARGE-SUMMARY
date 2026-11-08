from __future__ import annotations

from typing import Any
from uuid import UUID
from pydantic import BaseModel, ConfigDict, Field


class OcrWord(BaseModel):
    """A single word recognized by OCR, with confidence and bounding box.

    Confidence is an OCR engine score (0-100, or -1 when the engine cannot
    assign a confidence). It is NOT clinical confidence and must not be
    treated as verification of the recognized text.

    The optional ``id`` field is set after persistence to the extraction_pages
    table and serves as a stable reference for evidence traceability.

    Bounding box coordinates (left, top, width, height) refer to the
    preprocessed image as seen by the OCR engine. If image preprocessing
    changed dimensions (e.g. deskew), use ``preprocessing_metadata`` in
    ``OcrResult`` to map boxes back to the original image.
    """

    model_config = ConfigDict(extra="forbid")
    id: UUID | None = Field(
        default=None, description="Database-assigned ID after persistence (optional)"
    )
    text: str = Field(..., description="Recognized word text")
    confidence: float = Field(..., description="OCR engine confidence (0-100, or -1 if unavailable)")
    left: int = Field(..., ge=0, description="Left edge of bounding box (pixels)")
    top: int = Field(..., ge=0, description="Top edge of bounding box (pixels)")
    width: int = Field(..., ge=0, description="Width of bounding box (pixels)")
    height: int = Field(..., ge=0, description="Height of bounding box (pixels)")


class PreprocessingInfo(BaseModel):
    """Metadata about image preprocessing transformations applied before OCR.

    Tracks whether image dimensions or coordinate systems changed so that
    consumers can map OCR bounding boxes back to the original image if needed.
    """

    model_config = ConfigDict(extra="forbid")
    applied: bool = Field(default=False, description="Whether any preprocessing was applied")
    steps: list[str] = Field(default_factory=list, description="Preprocessing steps applied")
    original_size: list[int] | None = Field(
        default=None, description="Original image size [width, height]"
    )
    preprocessed_size: list[int] | None = Field(
        default=None, description="Preprocessed image size [width, height]"
    )
    scale_factor: float = Field(default=1.0, description="Scale factor from original to preprocessed")
    rotation_angle: float = Field(default=0.0, description="Rotation angle applied (degrees)")
    offset_x: int = Field(default=0, description="X offset from EXIF orientation")
    offset_y: int = Field(default=0, description="Y offset from EXIF orientation")


class OcrResult(BaseModel):
    """Result of OCR processing on a single page image.

    Fields are designed to keep OCR-derived content identifiable and
    distinguishable from natively extractable text.
    """

    model_config = ConfigDict(extra="forbid")
    success: bool = Field(..., description="Whether OCR completed without error")
    skipped: bool = Field(default=False, description="Whether OCR was skipped due to resource limits")
    text: str = Field(default="", description="Recognized text from the page image")
    confidence: float | None = Field(
        default=None,
        ge=0,
        le=100,
        description="Average OCR confidence score (0-100), if available",
    )
    error: str | None = Field(default=None, description="Error message if OCR failed")
    warnings: list[str] = Field(default_factory=list, description="Non-fatal OCR warnings")
    words: list[OcrWord] = Field(
        default_factory=list,
        description="Word-level OCR results with confidence and bounding boxes",
    )
    preprocessing: PreprocessingInfo | None = Field(
        default=None,
        description="Metadata about image preprocessing transformations applied",
    )
