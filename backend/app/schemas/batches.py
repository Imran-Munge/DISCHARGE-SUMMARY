from datetime import datetime
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, Field, model_validator


class BatchPatientSelection(BaseModel):
    model_config = {"extra": "forbid"}

    patient_id: UUID
    # Legacy compatibility only. New batches always create a fresh encounter
    # and intentionally ignore any encounter_id supplied by older clients.
    encounter_id: UUID | None = None


class PatientBatchCreateRequest(BaseModel):
    model_config = {"extra": "forbid"}

    patients: list[BatchPatientSelection] = Field(min_length=1, max_length=5)

    @model_validator(mode="after")
    def validate_unique_patients(self):
        patient_ids = [item.patient_id for item in self.patients]
        if len(patient_ids) != len(set(patient_ids)):
            raise ValueError("A patient can only appear once in a batch.")
        return self


class BatchPatientSummary(BaseModel):
    id: UUID
    patient_code: str
    name: str


class BatchEncounterSummary(BaseModel):
    id: UUID
    tenant_id: UUID
    encounter_number: str
    status: str


class PatientBatchItemResponse(BaseModel):
    id: UUID
    patient: BatchPatientSummary
    encounter: BatchEncounterSummary
    encounter_created: bool
    status: str
    processing_job_id: UUID | None = None
    attempt_count: int = 0
    max_attempts: int = 4
    next_attempt_at: datetime | None = None
    last_error_code: str | None = None
    finished_at: datetime | None = None
    finalized_pdf_available: bool = False
    finalized_draft_version_id: UUID | None = None
    summary_status: str | None = None
    pdf_status: Literal["none", "pending", "completed", "failed"] = "none"
    pdf_failure_reason: str | None = None
    pdf_draft_version_id: UUID | None = None
    created_at: datetime


class PatientBatchResponse(BaseModel):
    id: UUID
    status: str
    patient_count: int
    queued_count: int = 0
    processing_count: int = 0
    completed_count: int = 0
    failed_count: int = 0
    created_by_user_id: UUID
    created_at: datetime
    updated_at: datetime
    items: list[PatientBatchItemResponse] = Field(default_factory=list)
