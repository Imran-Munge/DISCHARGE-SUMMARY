from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field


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
