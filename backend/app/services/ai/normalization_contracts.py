from __future__ import annotations

from datetime import date, datetime
from typing import Any, Literal
from uuid import UUID
from pydantic import BaseModel, ConfigDict, Field, field_validator

# ---------------------------------------------------------------------------
# Status and traceability types
# ---------------------------------------------------------------------------

FindingStatus = Literal["present", "absent", "unknown", "conflicting", "active", "completed", "historical", "resolved", "ongoing", "primary", "secondary"]
NegationStatus = Literal["affirmed", "negated", "uncertain", "unknown"]
TemporalityStatus = Literal["current", "historical", "resolved", "future", "unknown"]
RelationshipType = Literal[
    "symptom_of",
    "diagnosis_of",
    "medication_for",
    "procedure_for",
    "allergy_to",
    "investigation_for",
    "follow_up_for",
    "causes",
    "associated_with",
]


class SourceReference(BaseModel):
    """A traceable reference to the origin of an extracted value.

    Follows the existing SourceArtifact.source_reference convention
    (e.g. "upload:{uuid}", optionally extended with "#page:n").
    """

    model_config = ConfigDict(extra="forbid")
    source_reference: str = Field(..., description="Reference to the source upload/artifact")
    raw_text: str = Field(..., description="Original source text from which the value was extracted")


class EvidenceReference(BaseModel):
    """A traceable reference to the original source of a clinical value.

    Distinguishes between four evidence sources:
    - ``native``: text extracted directly from a document (no OCR)
    - ``ocr``: text recognized from document images via OCR
    - ``transcription``: text obtained from audio transcription
    - ``provider``: AI-derived content, not original source evidence

    Provider-generated content is NOT treated as independently verified
    evidence and must not be silently accepted as clinically verified.

    OCR word references (``ocr_word_ids``) point to persisted OCR word
    records in the extraction_pages table when available.
    """

    model_config = ConfigDict(extra="forbid")
    evidence_source: Literal["native", "ocr", "transcription", "provider", "unknown"] = Field(
        ..., description="Origin of the evidence: native document text, OCR, audio transcription, AI provider, or unknown when provenance cannot be determined"
    )
    upload_id: UUID | None = Field(
        default=None, description="Original upload/document identifier"
    )
    page_number: int | None = Field(
        default=None, ge=1, description="Page number within the document (for native/ocr sources)"
    )
    audio_timestamp_seconds: float | None = Field(
        default=None, ge=0, description="Audio timestamp in seconds (for transcription sources)"
    )
    segment_index: int | None = Field(
        default=None, ge=0, description="Transcription segment index (for transcription sources)"
    )
    source_reference: str = Field(..., description="Source reference string (e.g. upload:{uuid}#page:3)")
    supporting_text: str = Field(..., description="Original source text span supporting this value")
    ocr_word_ids: list[UUID] | None = Field(
        default=None, description="References to persisted OCR word records (for ocr sources)"
    )
    extraction_method: str = Field(..., description="Extraction method used (e.g. 'pypdf', 'tesseract', 'whisper')")
    confidence_metadata: dict[str, Any] | None = Field(
        default=None, description="Relevant confidence metadata from the extraction source"
    )


class ClinicalRelationship(BaseModel):
    """A relationship between two clinical entities.

    Represents a semantic link between two clinical facts extracted from
    source documents. The relationship type describes the nature of the
    connection (e.g., symptom_of, medication_for, procedure_for).
    """

    model_config = ConfigDict(extra="forbid")
    source_entity: str = Field(..., description="Source entity text (e.g. 'chest pain')")
    source_field: str = Field(..., description="Field containing the source entity (e.g. 'symptoms[0].name')")
    target_entity: str = Field(..., description="Target entity text (e.g. 'myocardial infarction')")
    target_field: str = Field(..., description="Field containing the target entity (e.g. 'diagnoses[0].name')")
    relationship_type: RelationshipType = Field(..., description="Type of clinical relationship")
    source_reference: str = Field(..., description="Source reference supporting this relationship")
    confidence: float | None = Field(
        default=None, ge=0, le=100, description="Confidence score (0-100) for this relationship, if available"
    )


class NormalizedValue(BaseModel):
    """A value with traceability and conflict information.

    Multiple sources may contribute different values for the same field.
    When they disagree, status is "conflicting" and all values are retained.

    Every normalized value retains its supporting evidence references,
    which survive pipeline transformations and persistence.

    Clinical negation and temporality are tracked separately from the
    extraction status:
    - negation: Whether the value is affirmed, negated, uncertain, or unknown
    - temporality: Whether the condition is current, historical, resolved, future, or unknown

    A value can be present in the text but negated (e.g. "no fever") or
    historical (e.g. "history of diabetes"). These are distinct from the
    extraction status which indicates whether the value was found at all.
    """

    model_config = ConfigDict(extra="forbid")
    status: FindingStatus = Field(..., description="present, absent, unknown, or conflicting")
    values: list[str] = Field(default_factory=list, description="All distinct values seen across sources")
    source_references: list[SourceReference] = Field(default_factory=list)
    evidence_references: list[EvidenceReference] = Field(
        default_factory=list,
        description="Detailed evidence provenance for each contributing source",
    )
    selected_value: str | None = Field(
        default=None,
        description="Representative value when status is present/absent; None when unknown/conflicting",
    )
    confidence: float | None = Field(
        default=None, ge=0, le=100, description="Confidence score (0-100) for this value"
    )
    warnings: list[str] = Field(default_factory=list, description="Non-fatal warnings about this value")
    negation: NegationStatus = Field(
        default="unknown",
        description="Whether the value is affirmed, negated, uncertain, or unknown",
    )
    temporality: TemporalityStatus = Field(
        default="unknown",
        description="Whether the condition is current, historical, resolved, future, or unknown",
    )
    relationships: list[ClinicalRelationship] = Field(
        default_factory=list,
        description="Clinical relationships to other extracted entities",
    )

    @field_validator("values")
    @classmethod
    def _dedupe(cls, v: list[str]) -> list[str]:
        seen: set[str] = set()
        result: list[str] = []
        for item in v:
            if item not in seen:
                seen.add(item)
                result.append(item)
        return result

    @field_validator("selected_value")
    @classmethod
    def _validate_selected(cls, v: str | None, info) -> str | None:
        if v is not None and v not in info.data.get("values", []):
            raise ValueError("selected_value must be one of the listed values")
        return v


# ---------------------------------------------------------------------------
# Patient demographics
# ---------------------------------------------------------------------------


class PatientDemographics(BaseModel):
    """Normalized patient demographic information."""

    model_config = ConfigDict(extra="forbid")
    name: NormalizedValue = Field(default_factory=lambda: NormalizedValue(status="unknown"))
    date_of_birth: NormalizedValue = Field(
        default_factory=lambda: NormalizedValue(status="unknown")
    )
    age: NormalizedValue = Field(
        default_factory=lambda: NormalizedValue(status="unknown"),
        description="Documented or calculated patient age",
    )
    gender: NormalizedValue = Field(default_factory=lambda: NormalizedValue(status="unknown"))
    medical_record_number: NormalizedValue = Field(
        default_factory=lambda: NormalizedValue(status="unknown"),
        description="MRN or patient identifier",
    )
    ipd_number: NormalizedValue = Field(
        default_factory=lambda: NormalizedValue(status="unknown"),
        description="Inpatient department number, separate from MRN/UHID",
    )


# ---------------------------------------------------------------------------
# Encounter dates
# ---------------------------------------------------------------------------


class EncounterDates(BaseModel):
    """Normalized encounter timing information."""

    model_config = ConfigDict(extra="forbid")
    admission_date: NormalizedValue = Field(default_factory=lambda: NormalizedValue(status="unknown"))
    discharge_date: NormalizedValue = Field(default_factory=lambda: NormalizedValue(status="unknown"))


# ---------------------------------------------------------------------------
# Diagnoses
# ---------------------------------------------------------------------------


class Diagnosis(BaseModel):
    """A single diagnosis entry."""

    model_config = ConfigDict(extra="forbid")
    name: NormalizedValue = Field(default_factory=lambda: NormalizedValue(status="unknown"))
    code: NormalizedValue = Field(default_factory=lambda: NormalizedValue(status="unknown"))
    status: FindingStatus = Field(default="unknown")


# ---------------------------------------------------------------------------
# Clinical history and symptoms
# ---------------------------------------------------------------------------


class HistoryEntry(BaseModel):
    """A single history item (e.g. past medical history, family history)."""

    model_config = ConfigDict(extra="forbid")
    category: str = Field(..., description="e.g. 'past_medical', 'family', 'social'")
    text: NormalizedValue = Field(default_factory=lambda: NormalizedValue(status="unknown"))


class Symptom(BaseModel):
    """A single symptom entry."""

    model_config = ConfigDict(extra="forbid")
    name: NormalizedValue = Field(default_factory=lambda: NormalizedValue(status="unknown"))
    onset: NormalizedValue = Field(default_factory=lambda: NormalizedValue(status="unknown"))
    severity: NormalizedValue = Field(default_factory=lambda: NormalizedValue(status="unknown"))


# ---------------------------------------------------------------------------
# Examination findings
# ---------------------------------------------------------------------------


class ExaminationFinding(BaseModel):
    """A single physical examination finding."""

    model_config = ConfigDict(extra="forbid")
    system: str = Field(..., description="e.g. 'cardiovascular', 'respiratory', 'abdominal'")
    finding: NormalizedValue = Field(default_factory=lambda: NormalizedValue(status="unknown"))
    status: FindingStatus = Field(default="unknown")


# ---------------------------------------------------------------------------
# Investigations
# ---------------------------------------------------------------------------


class Investigation(BaseModel):
    """A single investigation (lab, imaging, etc.)."""

    model_config = ConfigDict(extra="forbid")
    name: NormalizedValue = Field(default_factory=lambda: NormalizedValue(status="unknown"))
    result: NormalizedValue = Field(default_factory=lambda: NormalizedValue(status="unknown"))
    unit: NormalizedValue = Field(default_factory=lambda: NormalizedValue(status="unknown"))
    reference_range: NormalizedValue = Field(default_factory=lambda: NormalizedValue(status="unknown"))
    status: FindingStatus = Field(default="unknown")


# ---------------------------------------------------------------------------
# Procedures
# ---------------------------------------------------------------------------


class Procedure(BaseModel):
    """A single procedure entry."""

    model_config = ConfigDict(extra="forbid")
    name: NormalizedValue = Field(default_factory=lambda: NormalizedValue(status="unknown"))
    date: NormalizedValue = Field(default_factory=lambda: NormalizedValue(status="unknown"))
    status: FindingStatus = Field(default="unknown")


# ---------------------------------------------------------------------------
# Medications
# ---------------------------------------------------------------------------


class Medication(BaseModel):
    """A single medication entry with dosage validation."""

    model_config = ConfigDict(extra="forbid")
    name: NormalizedValue = Field(default_factory=lambda: NormalizedValue(status="unknown"))
    strength: NormalizedValue = Field(
        default_factory=lambda: NormalizedValue(status="unknown"),
        description="Medication strength per unit (e.g. 500mg per tablet)",
    )
    dosage: NormalizedValue = Field(default_factory=lambda: NormalizedValue(status="unknown"))
    route: NormalizedValue = Field(default_factory=lambda: NormalizedValue(status="unknown"))
    frequency: NormalizedValue = Field(default_factory=lambda: NormalizedValue(status="unknown"))
    status: FindingStatus = Field(default="unknown")

    @field_validator("dosage")
    @classmethod
    def _validate_dosage(cls, v: NormalizedValue) -> NormalizedValue:
        """Flag dosage values that contain no numeric amount."""
        if v.status == "present" and v.selected_value:
            import re
            if not re.search(r"\d", v.selected_value):
                v.warnings.append(
                    f"Dosage value '{v.selected_value}' contains no numeric amount"
                )
        return v


# ---------------------------------------------------------------------------
# Allergies
# ---------------------------------------------------------------------------


class Allergy(BaseModel):
    """A single allergy entry."""

    model_config = ConfigDict(extra="forbid")
    allergen: NormalizedValue = Field(default_factory=lambda: NormalizedValue(status="unknown"))
    reaction: NormalizedValue = Field(default_factory=lambda: NormalizedValue(status="unknown"))
    status: FindingStatus = Field(default="unknown")


# ---------------------------------------------------------------------------
# Follow-up instructions
# ---------------------------------------------------------------------------


class FollowUpInstruction(BaseModel):
    """A single follow-up instruction."""

    model_config = ConfigDict(extra="forbid")
    text: NormalizedValue = Field(default_factory=lambda: NormalizedValue(status="unknown"))
    due_date: NormalizedValue = Field(default_factory=lambda: NormalizedValue(status="unknown"))


# ---------------------------------------------------------------------------
# Top-level normalized clinical data
# ---------------------------------------------------------------------------


class NormalizedClinicalData(BaseModel):
    """Aggregate of all normalized clinical information from one encounter.

    Fields are never silently overwritten. Conflicting values from multiple
    sources are retained and reported via NormalizedValue.status == "conflicting".
    """

    model_config = ConfigDict(extra="forbid")
    encounter_id: UUID
    patient_demographics: PatientDemographics = Field(default_factory=PatientDemographics)
    encounter_dates: EncounterDates = Field(default_factory=EncounterDates)
    diagnoses: list[Diagnosis] = Field(default_factory=list)
    history: list[HistoryEntry] = Field(default_factory=list)
    symptoms: list[Symptom] = Field(default_factory=list)
    examination_findings: list[ExaminationFinding] = Field(default_factory=list)
    investigations: list[Investigation] = Field(default_factory=list)
    procedures: list[Procedure] = Field(default_factory=list)
    medications: list[Medication] = Field(default_factory=list)
    allergies: list[Allergy] = Field(default_factory=list)
    follow_up: list[FollowUpInstruction] = Field(default_factory=list)
    missing_fields: list[str] = Field(default_factory=list)
    conflicting_fields: list[str] = Field(default_factory=list)
    source_references: list[str] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)


NormalizationStatus = Literal["success", "partial", "empty", "error"]


class NormalizationResult(BaseModel):
    """Result of normalizing clinical information from an encounter context."""

    model_config = ConfigDict(extra="forbid")
    encounter_id: UUID
    status: NormalizationStatus
    data: NormalizedClinicalData = Field(default_factory=NormalizedClinicalData)
    provider: str
    model: str | None = None
    # Token usage reported by the provider, when available. Never includes
    # patient document contents - only token counts and the model identifier.
    prompt_tokens: int | None = None
    completion_tokens: int | None = None
    total_tokens: int | None = None
    warnings: list[str] = Field(default_factory=list)
    errors: list[str] = Field(default_factory=list)
