"""Structured extraction schema matching the exact hospital discharge summary template.

This schema represents every field in the three-page reference PDF from
The Millennium Multispeciality Hospital & Diagnostic Center.
"""

from __future__ import annotations

from datetime import date, datetime
from typing import Literal, Optional
from uuid import UUID
from pydantic import BaseModel, ConfigDict, Field
from typing import get_args, get_type_hints


# ---------------------------------------------------------------------------
# Status and evidence types
# ---------------------------------------------------------------------------

ExtractionStatus = Literal["confirmed", "uncertain", "missing", "conflicting"]


class Evidence(BaseModel):
    """Evidence for an extracted field."""

    model_config = ConfigDict(extra="forbid")

    source_page: int = Field(..., ge=1, description="Page number in source document")
    source_text: str = Field(..., description="Original text span from source")
    confidence: int = Field(..., ge=0, le=100, description="Confidence score 0-100")
    extraction_method: str = Field(..., description="Method used: 'native', 'ocr', 'anthropic'")


class ExtractedField(BaseModel):
    """A field with value, status, and evidence."""

    model_config = ConfigDict(extra="forbid")

    value: Optional[str] = Field(default=None, description="Extracted value")
    status: ExtractionStatus = Field(
        default="missing",
        description="confirmed, uncertain, missing, or conflicting"
    )
    evidence: list[Evidence] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)


# ---------------------------------------------------------------------------
# Medication table row
# ---------------------------------------------------------------------------


class MedicationRow(BaseModel):
    """Single row in the treatment/medication table."""

    model_config = ConfigDict(extra="forbid", populate_by_name=True)

    serial_number: ExtractedField = Field(default_factory=lambda: ExtractedField())
    medicine: ExtractedField = Field(default_factory=lambda: ExtractedField())
    route: ExtractedField = Field(default_factory=lambda: ExtractedField())
    m_qty: ExtractedField = Field(default_factory=lambda: ExtractedField())
    a_qty: ExtractedField = Field(default_factory=lambda: ExtractedField())
    e_qty: ExtractedField = Field(default_factory=lambda: ExtractedField())
    n_qty: ExtractedField = Field(default_factory=lambda: ExtractedField())
    af_bf: ExtractedField = Field(default_factory=lambda: ExtractedField())
    duration: ExtractedField = Field(default_factory=lambda: ExtractedField())
    instructions: ExtractedField = Field(default_factory=lambda: ExtractedField())


# ---------------------------------------------------------------------------
# Page 1: Patient Details and Clinical Summary
# ---------------------------------------------------------------------------


class PatientDetails(BaseModel):
    """Patient identification and admission details from page 1."""

    model_config = ConfigDict(extra="forbid", populate_by_name=True)

    uhid: ExtractedField = Field(default_factory=lambda: ExtractedField(), alias="UHID")
    ipd_number: ExtractedField = Field(default_factory=lambda: ExtractedField(), alias="IPD_Number")
    patient_name: ExtractedField = Field(default_factory=lambda: ExtractedField(), alias="Patient_Name")
    address: ExtractedField = Field(default_factory=lambda: ExtractedField())
    age: ExtractedField = Field(default_factory=lambda: ExtractedField())
    gender: ExtractedField = Field(default_factory=lambda: ExtractedField())
    treating_consultant: ExtractedField = Field(default_factory=lambda: ExtractedField(), alias="Treating_Consultant")
    referring_doctor: ExtractedField = Field(default_factory=lambda: ExtractedField(), alias="Referring_Doctor")
    tpa: ExtractedField = Field(default_factory=lambda: ExtractedField(), alias="TPA")
    insurance: ExtractedField = Field(default_factory=lambda: ExtractedField())
    admission_date: ExtractedField = Field(default_factory=lambda: ExtractedField(), alias="Admission_Date")
    admission_time: ExtractedField = Field(default_factory=lambda: ExtractedField(), alias="Admission_Time")
    discharge_date: ExtractedField = Field(default_factory=lambda: ExtractedField(), alias="Discharge_Date")
    discharge_time: ExtractedField = Field(default_factory=lambda: ExtractedField(), alias="Discharge_Time")


class ClinicalSummary(BaseModel):
    """Clinical sections from page 1."""

    model_config = ConfigDict(extra="forbid", populate_by_name=True)

    chief_complaints: ExtractedField = Field(default_factory=lambda: ExtractedField(), alias="Chief_Complaints")
    condition_at_discharge: ExtractedField = Field(default_factory=lambda: ExtractedField(), alias="Condition_at_Discharge")
    diagnosis: ExtractedField = Field(default_factory=lambda: ExtractedField())
    investigation: ExtractedField = Field(default_factory=lambda: ExtractedField())
    treatment_given: list[MedicationRow] = Field(default_factory=list)


class Page1Data(BaseModel):
    """All extracted data from page 1."""

    model_config = ConfigDict(extra="forbid")

    patient_details: PatientDetails = Field(default_factory=PatientDetails)
    clinical_summary: ClinicalSummary = Field(default_factory=ClinicalSummary)


# ---------------------------------------------------------------------------
# Page 2: Treatment Advised, Follow-up, and Advice
# ---------------------------------------------------------------------------


class Page2Data(BaseModel):
    """All extracted data from page 2."""

    model_config = ConfigDict(extra="forbid", populate_by_name=True)

    treatment_advised: list[MedicationRow] = Field(default_factory=list)
    follow_up_date: ExtractedField = Field(default_factory=lambda: ExtractedField(), alias="Follow_Up_Date")
    advice_on_follow_up: ExtractedField = Field(default_factory=lambda: ExtractedField(), alias="Advice_On_Follow_Up")
    investigation_advised_on_fu: ExtractedField = Field(default_factory=lambda: ExtractedField(), alias="Investigation_Advised_On_F/U")
    advice_at_discharge: ExtractedField = Field(default_factory=lambda: ExtractedField(), alias="Advice_at_Discharge")
    discharge_summary_finalized_by: ExtractedField = Field(default_factory=lambda: ExtractedField(), alias="Discharge_Summary_Finalized_By")
    emergency_instructions: ExtractedField = Field(default_factory=lambda: ExtractedField(), alias="Emergency_Instructions")
    emergency_contact: ExtractedField = Field(default_factory=lambda: ExtractedField(), alias="Emergency_Contact")
    hindi_instructions: ExtractedField = Field(default_factory=lambda: ExtractedField(), alias="Hindi_Instructions")


# ---------------------------------------------------------------------------
# Page 3: End of Report and Authorization
# ---------------------------------------------------------------------------


class Page3Data(BaseModel):
    """All extracted data from page 3 (mostly static/blank)."""

    model_config = ConfigDict(extra="forbid", populate_by_name=True)

    # These are static template elements - not extracted from patient docs
    # but included for completeness
    patient_acknowledgement: ExtractedField = Field(default_factory=lambda: ExtractedField(), alias="Patient_Acknowledgement")
    discharge_card_received_by: ExtractedField = Field(default_factory=lambda: ExtractedField(), alias="Discharge_Card_Received_By")
    medical_officer: ExtractedField = Field(default_factory=lambda: ExtractedField(), alias="Medical_Officer")
    treating_doctor: ExtractedField = Field(default_factory=lambda: ExtractedField(), alias="Treating_Doctor")
    authorization_date: ExtractedField = Field(default_factory=lambda: ExtractedField(), alias="Authorization_Date")


# ---------------------------------------------------------------------------
# Complete extraction result
# ---------------------------------------------------------------------------


class DischargeSummaryExtraction(BaseModel):
    """Complete structured extraction matching the 3-page template."""

    model_config = ConfigDict(extra="forbid")

    # Document metadata
    source_document_pages: int = Field(..., ge=1, description="Number of pages in source document")
    extraction_timestamp: datetime = Field(default_factory=datetime.utcnow)
    extraction_model: str = Field(..., description="Model used for extraction")

    # Page-by-page data
    page1: Page1Data = Field(default_factory=Page1Data)
    page2: Page2Data = Field(default_factory=Page2Data)
    page3: Page3Data = Field(default_factory=Page3Data)

    # Global metadata
    global_warnings: list[str] = Field(default_factory=list)
    global_conflicts: list[str] = Field(default_factory=list)
    missing_critical_fields: list[str] = Field(default_factory=list)

    def get_all_medications(self) -> list[MedicationRow]:
        """Get all medication rows from both treatment tables."""
        return self.page1.clinical_summary.treatment_given + self.page2.treatment_advised

    def validate_completeness(self) -> list[str]:
        """Check for missing critical fields and return warnings."""
        warnings = []

        # Critical patient identifiers
        if self.page1.patient_details.patient_name.status == "missing":
            warnings.append("Patient name is missing")
        if self.page1.patient_details.uhid.status == "missing":
            warnings.append("UHID is missing")
        if self.page1.patient_details.ipd_number.status == "missing":
            warnings.append("IPD Number is missing")

        # Critical clinical data
        if self.page1.clinical_summary.diagnosis.status == "missing":
            warnings.append("Diagnosis is missing")
        if not self.page1.clinical_summary.treatment_given and not self.page2.treatment_advised:
            warnings.append("No medications found in treatment tables")

        # Dates
        if self.page1.patient_details.admission_date.status == "missing":
            warnings.append("Admission date is missing")
        if self.page1.patient_details.discharge_date.status == "missing":
            warnings.append("Discharge date is missing")

        return warnings


# ---------------------------------------------------------------------------
# PDF Generation Input Schema
# ---------------------------------------------------------------------------


class PDFTemplateData(BaseModel):
    """Data structure for populating the exact PDF template.

    This is the validated, cleaned version of the extraction that gets
    passed to the PDF renderer. All fields are simple strings (not ExtractedField)
    because validation has already occurred.
    """

    model_config = ConfigDict(extra="forbid", populate_by_name=True)

    # Hospital branding (static from hospital profile)
    hospital_name: str = "The Millennium Multispeciality Hospital & Diagnostic Center"
    hospital_address: str = "9, Ulwe, Navi Mumbai, Maharashtra - 410206"
    hospital_phone: str = "9004070463"
    hospital_logo: Optional[bytes] = Field(default=None, description="Hospital logo image bytes (JPEG/PNG)")
    hospital_emblem: Optional[bytes] = Field(default=None, description="Hospital emblem image bytes (JPEG/PNG)")

    # Patient details
    uhid: str = ""
    ipd_number: str = ""
    patient_name: str = ""
    address: str = ""
    date_of_birth: str = ""
    age: str = ""
    gender: str = ""
    treating_consultant: str = ""
    referring_doctor: str = ""
    tpa: str = ""
    insurance: str = ""
    admission_date: str = ""
    admission_time: str = ""
    discharge_date: str = ""
    discharge_time: str = ""
    patient_and_encounter_details_note: str = ""
    admission_details_note: str = ""

    # Clinical sections
    chief_complaints: str = ""
    clinical_history: str = ""
    examination_findings: str = ""
    condition_at_discharge: str = ""
    diagnosis: str = ""
    investigation: str = ""

    # Treatment Given (page 1)
    treatment_given: list[dict] = Field(default_factory=list)  # List of medication dicts
    procedures_and_treatment: str = ""

    # Treatment Advised (page 2)
    treatment_advised: list[dict] = Field(default_factory=list)

    # Page 2 sections
    follow_up_date: str = ""
    advice_on_follow_up: str = ""
    investigation_advised_on_fu: str = ""
    advice_at_discharge: str = ""
    discharge_summary_finalized_by: str = ""
    emergency_instructions: str = ""
    emergency_contact: str = ""
    hindi_instructions: str = ""

    # Page 3 (mostly blank/static)
    # No patient-specific data needed for page 3

    @classmethod
    def from_extraction(cls, extraction: DischargeSummaryExtraction) -> "PDFTemplateData":
        """Create template data from validated extraction."""

        def get_value(field: ExtractedField) -> str:
            if field.status == "confirmed" and field.value:
                return field.value
            elif field.status == "uncertain" and field.value:
                return f"[Uncertain] {field.value}"
            elif field.status == "conflicting" and field.value:
                return f"[Conflicting] {field.value}"
            return ""

        def get_med_rows(rows: list[MedicationRow]) -> list[dict]:
            result = []
            for row in rows:
                result.append({
                    "serial_number": get_value(row.serial_number),
                    "medicine": get_value(row.medicine),
                    "route": get_value(row.route),
                    "m_qty": get_value(row.m_qty),
                    "a_qty": get_value(row.a_qty),
                    "e_qty": get_value(row.e_qty),
                    "n_qty": get_value(row.n_qty),
                    "af_bf": get_value(row.af_bf),
                    "duration": get_value(row.duration),
                    "instructions": get_value(row.instructions),
                })
            return result

        return cls(
            uhid=get_value(extraction.page1.patient_details.uhid),
            ipd_number=get_value(extraction.page1.patient_details.ipd_number),
            patient_name=get_value(extraction.page1.patient_details.patient_name),
            address=get_value(extraction.page1.patient_details.address),
            age=get_value(extraction.page1.patient_details.age),
            gender=get_value(extraction.page1.patient_details.gender),
            treating_consultant=get_value(extraction.page1.patient_details.treating_consultant),
            referring_doctor=get_value(extraction.page1.patient_details.referring_doctor),
            tpa=get_value(extraction.page1.patient_details.tpa),
            insurance=get_value(extraction.page1.patient_details.insurance),
            admission_date=get_value(extraction.page1.patient_details.admission_date),
            admission_time=get_value(extraction.page1.patient_details.admission_time),
            discharge_date=get_value(extraction.page1.patient_details.discharge_date),
            discharge_time=get_value(extraction.page1.patient_details.discharge_time),
            chief_complaints=get_value(extraction.page1.clinical_summary.chief_complaints),
            condition_at_discharge=get_value(extraction.page1.clinical_summary.condition_at_discharge),
            diagnosis=get_value(extraction.page1.clinical_summary.diagnosis),
            investigation=get_value(extraction.page1.clinical_summary.investigation),
            treatment_given=get_med_rows(extraction.page1.clinical_summary.treatment_given),
            treatment_advised=get_med_rows(extraction.page2.treatment_advised),
            follow_up_date=get_value(extraction.page2.follow_up_date),
            advice_on_follow_up=get_value(extraction.page2.advice_on_follow_up),
            investigation_advised_on_fu=get_value(extraction.page2.investigation_advised_on_fu),
            advice_at_discharge=get_value(extraction.page2.advice_at_discharge),
            discharge_summary_finalized_by=get_value(extraction.page2.discharge_summary_finalized_by),
            emergency_instructions=get_value(extraction.page2.emergency_instructions),
            emergency_contact=get_value(extraction.page2.emergency_contact),
            hindi_instructions=get_value(extraction.page2.hindi_instructions),
        )
