from __future__ import annotations
from typing import Literal
from uuid import UUID
from pydantic import BaseModel, ConfigDict, Field

from app.services.ai.transcription_contracts import TranscriptionResult
from app.services.ai.normalization_contracts import EvidenceReference
from app.services.ai.extraction_schema import DischargeSummaryExtraction

ArtifactKind = Literal["document", "audio", "transcript"]


class EvidenceSourceInfo(BaseModel):
    """Enriched source reference with evidence provenance information.

    Carries the evidence source classification (native/ocr/transcription/provider)
    and supporting metadata from extraction through normalization.
    """

    model_config = ConfigDict(extra="forbid")
    source_reference: str = Field(..., description="Source reference string (e.g. upload:{uuid}#page:3)")
    text: str = Field(..., description="Extracted text from this source")
    evidence_source: Literal["native", "ocr", "transcription", "provider"] = Field(
        ..., description="Origin of the evidence"
    )
    page_number: int | None = Field(
        default=None, ge=1, description="Page number within the document (for native/ocr sources)"
    )
    ocr_word_ids: list[UUID] | None = Field(
        default=None, description="References to persisted OCR word records (for ocr sources)"
    )
    is_blank: bool = Field(
        default=False, description="Whether the page appears blank (no text extracted)"
    )
    is_ocr_failed: bool = Field(
        default=False, description="Whether OCR was attempted but failed on this page"
    )


class SourceArtifact(BaseModel):
    model_config = ConfigDict(extra="forbid")
    upload_id: UUID
    kind: ArtifactKind
    filename: str
    content_type: str
    status: str
    source_reference: str
    storage_key: str | None = None

class EncounterContext(BaseModel):
    model_config = ConfigDict(extra="forbid")
    schema_version: Literal["1.0"] = "1.0"
    tenant_id: UUID
    encounter_id: UUID
    patient_id: UUID
    encounter_number: str
    template_type: str
    clinical_notes: str | None = None
    artifacts: list[SourceArtifact] = Field(default_factory=list)
    transcripts: list[str] = Field(default_factory=list)
    transcript_sources: dict[UUID, str] = Field(default_factory=dict)
    transcription_results: dict[UUID, TranscriptionResult] = Field(default_factory=dict)
    document_page_sources: dict[UUID, list[tuple[str, str]]] = Field(default_factory=dict)
    document_evidence_sources: dict[UUID, list[EvidenceSourceInfo]] = Field(
        default_factory=dict,
        description="Enriched evidence source info for document pages (native/ocr classification)",
    )
    mapped_document_extractions: dict[UUID, DischargeSummaryExtraction] = Field(
        default_factory=dict,
        description="Deterministic structured extraction results keyed by source upload",
    )
    warnings: list[str] = Field(default_factory=list)

class DraftSection(BaseModel):
    model_config = ConfigDict(extra="forbid")
    text: str = ""
    source_references: list[str] = Field(default_factory=list)
    evidence_references: list[EvidenceReference] = Field(
        default_factory=list,
        description="Detailed evidence provenance for each source contributing to this section",
    )
    missing_information: list[str] = Field(default_factory=list)
    conflicts: list[str] = Field(default_factory=list)

class StructuredDischargeDraft(BaseModel):
    model_config = ConfigDict(extra="forbid")
    schema_version: Literal["1.0"] = "1.0"
    status: Literal["mock", "draft"] = "mock"
    sections: dict[str, DraftSection] = Field(default_factory=dict)
    global_warnings: list[str] = Field(default_factory=list)
    requires_clinician_review: Literal[True] = True

class GenerationResult(BaseModel):
    model_config = ConfigDict(extra="forbid")
    provider: str
    model: str
    draft: StructuredDischargeDraft
    input_artifact_ids: list[UUID] = Field(default_factory=list)
    # Token usage reported by the provider, when available. Never includes
    # patient document contents - only token counts and the model identifier.
    prompt_tokens: int | None = None
    completion_tokens: int | None = None
    total_tokens: int | None = None
