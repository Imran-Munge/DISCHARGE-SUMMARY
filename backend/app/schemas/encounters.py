from datetime import datetime
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, Field, model_validator

from app.services.ai.normalization_contracts import EvidenceReference


TemplateType = Literal["standard", "medicine", "surgical", "obstetrics"]
EncounterStatus = Literal["draft", "in_progress", "completed", "cancelled"]


class SummaryResponse(BaseModel):
    id: UUID
    template_type: TemplateType
    clinical_notes: str | None
    status: Literal["draft", "in_review", "approved", "finalized"]
    created_at: datetime
    updated_at: datetime


class PatientSummary(BaseModel):
    id: UUID
    patient_code: str
    name: str


class EncounterBase(BaseModel):
    patient_id: UUID
    admission_date: datetime | None = None
    discharge_date: datetime | None = None
    department: str | None = Field(default=None, max_length=160)
    ward: str | None = Field(default=None, max_length=160)
    bed_number: str | None = Field(default=None, max_length=32)
    attending_doctor_id: UUID | None = None
    discharge_type: str | None = Field(default=None, max_length=32)
    discharge_condition: str | None = Field(default=None, max_length=160)

    @model_validator(mode="after")
    def validate_dates(self):
        if self.admission_date and self.discharge_date and self.discharge_date < self.admission_date:
            raise ValueError("Discharge date cannot be before admission date.")
        return self


class EncounterCreate(EncounterBase):
    template_type: TemplateType = "standard"
    clinical_notes: str | None = Field(default=None, max_length=100000)


class EncounterUpdate(BaseModel):
    admission_date: datetime | None = None
    discharge_date: datetime | None = None
    department: str | None = Field(default=None, max_length=160)
    ward: str | None = Field(default=None, max_length=160)
    bed_number: str | None = Field(default=None, max_length=32)
    attending_doctor_id: UUID | None = None
    discharge_type: str | None = Field(default=None, max_length=32)
    discharge_condition: str | None = Field(default=None, max_length=160)
    status: EncounterStatus | None = None
    template_type: TemplateType | None = None
    clinical_notes: str | None = Field(default=None, max_length=100000)

    @model_validator(mode="after")
    def validate_dates(self):
        if self.admission_date and self.discharge_date and self.discharge_date < self.admission_date:
            raise ValueError("Discharge date cannot be before admission date.")
        return self


class EncounterResponse(BaseModel):
    id: UUID
    draft_version_id: UUID | None = None
    tenant_id: UUID
    patient: PatientSummary
    encounter_number: str
    admission_date: datetime | None
    discharge_date: datetime | None
    department: str | None
    ward: str | None
    bed_number: str | None
    attending_doctor_id: UUID | None
    discharge_type: str | None
    discharge_condition: str | None
    status: EncounterStatus
    created_by_user_id: UUID
    created_at: datetime
    updated_at: datetime
    summary: SummaryResponse | None


# ---------------------------------------------------------------------------
# Draft section editing
# ---------------------------------------------------------------------------


class DraftSectionEditRequest(BaseModel):
    """Request to update a section on the exact reviewed draft revision."""
    model_config = {"extra": "forbid"}
    draft_version_id: UUID
    expected_content_revision: int = Field(..., ge=1)
    text: str = Field(..., min_length=1, max_length=100000)


class DraftSectionEditResponse(BaseModel):
    """Response after editing a draft section."""
    model_config = {"extra": "forbid"}
    section_key: str
    text: str
    source_references: list[str] = Field(default_factory=list)
    evidence_references: list[EvidenceReference] = Field(default_factory=list)
    missing_information: list[str] = Field(default_factory=list)
    conflicts: list[str] = Field(default_factory=list)


class DraftSectionUpdateResponse(DraftSectionEditResponse):
    encounter_id: UUID
    draft_version_id: UUID
    content_revision: int


class DoctorReviewDecisionRequest(BaseModel):
    """Request to record a doctor's review decision for a draft summary."""

    model_config = {"extra": "forbid"}
    decision: Literal["approved", "rejected", "requested_changes"]
    expected_content_revision: int | None = Field(default=None, ge=1)
    comments: str | None = None
    acknowledge_unresolved_findings: bool = False


class FinalizeRequest(BaseModel):
    """Request to finalize a draft discharge summary and trigger PDF generation.

    Finalization is distinct from doctor approval: it records that an
    appropriately authorized hospital user has confirmed the draft and
    requested PDF generation. It does not record a doctor identity or a
    doctor approval decision.
    """

    model_config = {"extra": "forbid"}
    draft_version_id: UUID
    expected_content_revision: int = Field(..., ge=1)
    acknowledge_unresolved_findings: bool = False
    comments: str | None = None


class DraftDetailsResponse(BaseModel):
    """Full draft details for doctor review."""
    model_config = {"extra": "forbid"}
    encounter_id: UUID
    draft_version_id: UUID
    execution_id: UUID | None = None
    summary_status: Literal["draft", "in_review", "approved", "finalized"]
    version_number: int
    content_revision: int
    sections: dict[str, DraftSectionEditResponse] = Field(default_factory=dict)
    validation_issues: list[dict] = Field(default_factory=list)
    validation_status: Literal["valid", "info_only", "warnings", "errors", "critical"] | None = None
    validation_summary: str | None = None
    validation_is_current: bool = False
    warnings: list[str] = Field(default_factory=list)
    missing_information: list[str] = Field(default_factory=list)
    conflicts: list[str] = Field(default_factory=list)
    requires_clinician_review: bool = True


class ClinicalValidationResponse(BaseModel):
    """Response from explicit deterministic clinical validation of a draft."""
    model_config = {"extra": "forbid"}
    encounter_id: UUID
    draft_version_id: UUID
    generation_run_id: UUID | None = None
    content_revision: int
    status: Literal["valid", "info_only", "warnings", "errors", "critical"]
    can_proceed_to_review: bool
    summary: str | None = None
    issues: list[dict] = Field(default_factory=list)
    executed: bool = True
    already_current: bool = False


# ---------------------------------------------------------------------------
# PDF generation
# ---------------------------------------------------------------------------


class PDFGenerationResponse(BaseModel):
    """Response after requesting PDF generation."""
    model_config = {"extra": "forbid"}
    encounter_id: UUID
    draft_version_id: UUID
    status: Literal["pending", "completed", "failed"]
    generation_date: datetime | None = None
    download_url: str | None = None
    failure_reason: str | None = None


class PDFDownloadResponse(BaseModel):
    """Secure download URL for an approved PDF."""
    model_config = {"extra": "forbid"}
    encounter_id: UUID
    draft_version_id: UUID
    download_url: str
    expires_in_seconds: int = 300
