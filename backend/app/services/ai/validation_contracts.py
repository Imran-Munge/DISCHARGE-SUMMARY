from __future__ import annotations

from datetime import date
from typing import Literal
from uuid import UUID
from pydantic import BaseModel, ConfigDict, Field


ValidationSeverity = Literal["info", "warning", "error", "critical"]


class ValidationIssue(BaseModel):
    """A single validation issue found during draft validation.

    Each issue includes a severity classification, field/section identifier,
    description, and relevant source references for traceability.
    """

    model_config = ConfigDict(extra="forbid")
    severity: ValidationSeverity = Field(..., description="Severity level: info, warning, error, or critical")
    field: str = Field(..., description="Field or section identifier where the issue was found")
    description: str = Field(..., description="Human-readable description of the issue")
    source_references: list[str] = Field(default_factory=list, description="Source references related to this issue")
    section: str | None = Field(default=None, description="Draft section identifier, if applicable")


class ValidationResult(BaseModel):
    """Structured validation result for a draft and its underlying normalized data.

    The overall status reflects the highest severity issue found:
    - "valid" if no issues
    - "info_only" if only info-level issues
    - "warnings" if warning-level issues exist
    - "errors" if error-level issues exist
    - "critical" if critical-level issues exist
    """

    model_config = ConfigDict(extra="forbid")
    encounter_id: UUID
    status: Literal["valid", "info_only", "warnings", "errors", "critical"]
    issues: list[ValidationIssue] = Field(default_factory=list)
    summary: str = Field(default="", description="Human-readable summary of validation outcome")
    can_proceed_to_review: bool = Field(
        default=False,
        description="Whether the draft can proceed to clinician review "
        "(false if any error or critical issues exist)",
    )


# ---------------------------------------------------------------------------
# Validation rule definitions (documented rationale for each required field)
# ---------------------------------------------------------------------------

REQUIRED_PATIENT_FIELDS = [
    ("patient_demographics.name", "Patient name is required for identification and record matching."),
    ("patient_demographics.date_of_birth", "Date of birth is required for age-based clinical decisions and record matching."),
    ("patient_demographics.medical_record_number", "MRN is required for patient record linkage across encounters."),
]

REQUIRED_ENCOUNTER_FIELDS = [
    ("encounter_dates.admission_date", "Admission date is required to establish the encounter timeline."),
    ("encounter_dates.discharge_date", "Discharge date is required to define the episode of care."),
]

REQUIRED_CLINICAL_FIELDS = [
    ("final_diagnosis", "A final diagnosis is required for a discharge summary to be clinically actionable."),
]

# Medication sub-fields that are required when a medication is present
REQUIRED_MEDICATION_SUBFIELDS = [
    ("dosage", "Medication dosage is required for safe administration."),
    ("route", "Administration route is required for safe medication delivery."),
    ("frequency", "Dosing frequency is required for safe medication scheduling."),
]

# Investigation sub-fields that are required when an investigation is present
REQUIRED_INVESTIGATION_SUBFIELDS = [
    ("unit", "Measurement unit is required to interpret investigation results correctly."),
]
