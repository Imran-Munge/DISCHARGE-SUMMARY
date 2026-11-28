from __future__ import annotations
from dataclasses import dataclass
from typing import Literal
from uuid import UUID
from pydantic import BaseModel, ConfigDict, Field, PrivateAttr

from app.services.ai.ocr_contracts import OcrWord

ExtractionStatus = Literal["success", "empty", "corrupted", "unsupported", "error", "timeout"]


@dataclass(frozen=True, slots=True)
class NativeTextSpan:
    """Positioned native PDF text retained only for in-process layout parsing."""

    text: str
    x: float
    y: float


class PageExtraction(BaseModel):
    """A single page-level extraction result.

    source_reference follows the same convention as SourceArtifact.source_reference
    (e.g. "upload:{uuid}"), extended with a page fragment (e.g. "#page:3").
    """

    model_config = ConfigDict(extra="forbid")
    page_number: int = Field(ge=1, description="1-indexed page number within the document")
    text: str = Field(default="", description="Extracted text for this page")
    source_reference: str = Field(..., description="Reference to the source upload and page")
    ocr_applied: bool = Field(default=False, description="Whether OCR was used to extract this page")
    ocr_words: list[OcrWord] = Field(
        default_factory=list,
        description="Word-level OCR results (text, confidence, bounding boxes), if OCR was applied",
    )
    is_blank: bool = Field(
        default=False, description="Whether the page appears blank (no text, no OCR content)"
    )
    is_image_only: bool = Field(
        default=False, description="Whether the page contains only image content "
        "(no native text, OCR was required to extract text)"
    )
    is_ocr_failed: bool = Field(
        default=False, description="Whether OCR was attempted but failed on this page"
    )
    _native_text_spans: list[NativeTextSpan] = PrivateAttr(default_factory=list)


class DocumentExtractionResult(BaseModel):
    """Result of extracting text from a single uploaded document.

    Kept independent of AI provider logic and discharge-summary generation.
    Designed to later integrate with EncounterContext and SourceArtifact.
    """

    model_config = ConfigDict(extra="forbid")
    upload_id: UUID
    filename: str
    content_type: str
    status: ExtractionStatus
    pages: list[PageExtraction] = Field(default_factory=list)
    full_text: str = Field(default="", description="All extracted text concatenated with page breaks")
    page_count: int = Field(default=0, ge=0)
    warnings: list[str] = Field(default_factory=list)
    errors: list[str] = Field(default_factory=list)
    retryable: bool = Field(default=False, description="Whether the failure is transient and may be retried")
    annotation_count: int = Field(
        default=0, ge=0, description="Number of PDF annotations/form fields detected on pages"
    )
