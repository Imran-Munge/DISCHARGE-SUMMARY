from __future__ import annotations
from typing import Literal
from uuid import UUID
from pydantic import BaseModel, ConfigDict, Field

from app.services.ai.transcription_contracts import TranscriptionResult

ArtifactKind = Literal["document", "audio", "transcript"]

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
    warnings: list[str] = Field(default_factory=list)

class DraftSection(BaseModel):
    model_config = ConfigDict(extra="forbid")
    text: str = ""
    source_references: list[str] = Field(default_factory=list)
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
