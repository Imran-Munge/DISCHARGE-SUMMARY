"""Mapper that converts raw PDF extraction results to structured discharge summary extraction schema.

This service deterministically extracts clinical information from the raw text extracted by PyMuPDF
and/or Tesseract OCR, mapping it to the DischargeSummaryExtraction schema with proper evidence tracking.

Never invents values. If information is absent, keeps it missing and flags it for doctor review.
"""

from __future__ import annotations

from typing import Optional
from uuid import UUID

from app.services.ai.extraction_contracts import DocumentExtractionResult
from app.services.ai.extraction_schema import (
    DischargeSummaryExtraction,
    Page1Data,
    PatientDetails,
    ClinicalSummary,
    ExtractionStatus,
    ExtractedField,
    MedicationRow,
)


def extract_uhid(text: str) -> ExtractedField:
    """Extract UHID number from text."""
    field = ExtractedField(status=ExtractionStatus.missing)
    # Look for UHID pattern
    import re
    matches = re.findall(r"UHID[:\s]+(\S+)", text, re.IGNORECASE)
    if matches:
        value = matches[0]
        field.value = value
        field.status = ExtractionStatus.confirmed
    return field


def extract_ipd_number(text: str) -> ExtractedField:
    """Extract IPD number from text."""
    field = ExtractedField(status=ExtractionStatus.missing)
    matches = re.findall(r"IPD[:\s]+(\S+)", text, re.IGNORECASE)
    if matches:
        value = matches[0]
        field.value = value
        field.status = ExtractionStatus.confirmed
    return field


def extract_patient_name(text: str) -> ExtractedField:
    """Extract patient name from text."""
    field = ExtractedField(status=ExtractionStatus.missing)
    # Look for "Patient Name:" or similar patterns
    matches = re.findall(r"Patient Name[:\s]+(.+?)(?:\n|$)", text, re.IGNORECASE)
    if matches:
        value = matches[0].strip()
        field.value = value
        field.status = ExtractionStatus.confirmed
    return field


def extract_address(text: str) -> ExtractedField:
    """Extract patient address from text."""
    field = ExtractedField(status=ExtractionStatus.missing)
    matches = re.findall(r"Address[:\s]+(.+?)(?:\n|Patient|Gender|Age|Phone|UHID|IPD)", text, re.IGNORECASE)
    if matches:
        value = matches[0].strip()
        field.value = value
        field.status = ExtractionStatus.confirmed
    return field


def extract_age(text: str) -> ExtractedField:
    """Extract patient age from text."""
    field = ExtractedField(status=ExtractionStatus.missing)
    matches = re.findall(r"Age[:\s]+(\S+)", text, re.IGNORECASE)
    if matches:
        value = matches[0]
        field.value = value
        field.status = ExtractionStatus.confirmed
    return field


def extract_gender(text: str) -> ExtractedField:
    """Extract patient gender from text."""
    field = ExtractedField(status=ExtractionStatus.missing)
    matches = re.findall(r"Gender[:\s]+(\S+)", text, re.IGNORECASE)
    if matches:
        value = matches[0]
        field.value = value
        field.status = ExtractionStatus.confirmed
    return field


def extract_treating_consultant(text: str) -> ExtractedField:
    """Extract treating consultant from text."""
    field = ExtractedField(status=ExtractionStatus.missing)
    matches = re.findall(r"Treating Consultant[:\s]+(.+?)(?:\n|Referring|TPA|IPD|UHID)", text, re.IGNORECASE)
    if matches:
        value = matches[0].strip()
        field.value = value
        field.status = ExtractionStatus.confirmed
    return field


def extract_referring_doctor(text: str) -> ExtractedField:
    """Extract referring doctor from text."""
    field = ExtractedField(status=ExtractionStatus.missing)
    matches = re.findall(r"Ref[.\s]?By[:\s]+(.+?)(?:\n|TPA|IPD|UHID|Admission)", text, re.IGNORECASE)
    if matches:
        value = matches[0].strip()
        field.value = value
        field.status = ExtractionStatus.confirmed
    return field


def extract_tpa(text: str) -> ExtractedField:
    """Extract TPA information from text."""
    field = ExtractedField(status=ExtractionStatus.missing)
    matches = re.findall(r"TPA[:\s]+(.+?)(?:\n|Insurance|Patient|Admission)", text, re.IGNORECASE)
    if matches:
        value = matches[0].strip()
        field.value = value
        field.status = ExtractionStatus.confirmed
    return field


def extract_insurance(text: str) -> ExtractedField:
    """Extract insurance information from text."""
    field = ExtractedField(status=ExtractionStatus.missing)
    matches = re.findall(r"Insurance[:\s]+(.+?)(?:\n|TPA|Discharge|Admission)", text, re.IGNORECASE)
    if matches:
        value = matches[0].strip()
        field.value = value
        field.status = ExtractionStatus.confirmed
    return field


def extract_admission_date(text: str) -> ExtractedField:
    """Extract admission date from text."""
    field = ExtractedField(status=ExtractionStatus.missing)
    import re
    # Common date formats: DD/MM/YYYY, MM/DD/YYYY, YYYY-MM-DD
    matches = re.findall(r"Admission Date[:\s]+(\d{1,2}[/\-\]\d{2,4})", text)
    if matches:
        value = matches[0]
        field.value = value
        field.status = ExtractionStatus.confirmed
    # Also try "Admitted on" pattern
    matches2 = re.findall(r"Admitted on[:\s]+(\d{1,2}[/\-\]\d{2,4})", text)
    if matches2 and field.status == ExtractionStatus.missing:
        value = matches2[0]
        field.value = value
        field.status = ExtractionStatus.confirmed
    return field


def extract_discharge_date(text: str) -> ExtractedField:
    """Extract discharge date from text."""
    field = ExtractedField(status=ExtractionStatus.missing)
    import re
    matches = re.findall(r"Discharge Date[:\s]+(\d{1,2}[/\-\]\d{2,4})", text)
    if matches:
        value = matches[0]
        field.value = value
        field.status = ExtractionStatus.confirmed
    # Also try "Discharged on" pattern
    matches2 = re.findall(r"Discharged on[:\s]+(\d{1,2}[/\-\]\d{2,4})", text)
    if matches2 and field.status == ExtractionStatus.missing:
        value = matches2[0]
        field.value = value
        field.status = ExtractionStatus.confirmed
    return field


def extract_chief_complaints(text: str) -> ExtractedField:
    """Extract chief complaints from text."""
    field = ExtractedField(status=ExtractionStatus.missing)
    import re
    # Look for "CHIEF COMPLAINTS:" section
    matches = re.findall(r"CHIEF COMPLAINTS[:\n](.+?)(?=CONDITION|DIAGNOSIS|INVESTIGATION|TREATMENT|$)", text, re.IGNORECASE | re.DOTALL)
    if matches:
        value = matches[0].strip()
        field.value = value
        field.status = ExtractionStatus.confirmed
    # Also try "Chief Complaint" singular
    if field.status == ExtractionStatus.missing:
        matches2 = re.findall(r"Chief Complaint[:\n](.+?)(?=[\n\s]*(?:Condition|Diagnosis|Investigation|Treatment|$))", text, re.IGNORECASE | re.DOTALL)
        if matches2:
            value = matches2[0].strip()
            field.value = value
            field.status = ExtractionStatus.confirmed
    return field


def extract_condition_at_discharge(text: str) -> ExtractedField:
    """Extract condition at time of discharge from text."""
    field = ExtractedField(status=ExtractionStatus.missing)
    import re
    matches = re.findall(r"CONDITION AT TIME OF DISCHARGE[:\n](.+?)(?=DIAGNOSIS|INVESTIGATION|TREATMENT|$)", text, re.IGNORECASE | re.DOTALL)
    if matches:
        value = matches[0].strip()
        field.value = value
        field.status = ExtractionStatus.confirmed
    # Also try "Condition at discharge"
    if field.status == ExtractionStatus.missing:
        matches2 = re.findall(r"Condition at Discharge[:\n](.+?)(?=[\n\s]*(?:Diagnosis|Investigation|Treatment|$))", text, re.IGNORECASE | re.DOTALL)
        if matches2:
            value = matches2[0].strip()
            field.value = value
            field.status = ExtractionStatus.confirmed
    return field


def extract_diagnosis(text: str) -> ExtractedField:
    """Extract diagnosis from text."""
    field = ExtractedField(status=ExtractionStatus.missing)
    import re
    # Look for "DIAGNOSIS:" section
    matches = re.findall(r"DIAGNOSIS[:\n](.+?)(?=INVESTIGATION|TREATMENT|INVESTIGATION ADVISED|FOLLOW|$)", text, re.IGNORECASE | re.DOTALL)
    if matches:
        value = matches[0].strip()
        field.value = value
        field.status = ExtractionStatus.confirmed
    # Also try "Final Diagnosis"
    if field.status == ExtractionStatus.missing:
        matches2 = re.findall(r"Final Diagnosis[:\n](.+?)(?=[\n\s]*(?:Investigation|Treatment|Follow|$))", text, re.IGNORECASE | re.DOTALL)
        if matches2:
            value = matches2[0].strip()
            field.value = value
            field.status = ExtractionStatus.confirmed
    return field


def extract_investigation(text: str) -> ExtractedField:
    """Extract investigation from text."""
    field = ExtractedField(status=ExtractionStatus.missing)
    import re
    matches = re.findall(r"INVESTIGATION[:\n](.+?)(?=TREATMENT|INVESTIGATION ADVISED|FOLLOW|$)", text, re.IGNORECASE | re.DOTALL)
    if matches:
        value = matches[0].strip()
        field.value = value
        field.status = ExtractionStatus.confirmed
    return field


def extract_treatment_given(text: str) -> list[MedicationRow]:
    """Extract treatment/medications given from text."""
    medications = []
    import re
    
    # Look for medication patterns
    # Common patterns: "Medicine: X, Route: Y, Duration: Z"
    # or table-like structure
    
    # Split by common medication section markers
    sections = re.split(r"TREATMENT GIVEN|MEDICINE|MEDICATIONS", text, re.IGNORECASE)
    
    # If we have a "TREATMENT GIVEN" section, extract from it
    for section in sections:
        if "TREATMENT GIVEN" in section.upper() or "MEDICATION" in section.upper():
            # Look for medicine names
            med_matches = re.findall(r"([A-Z][a-z]+(?:\s+[A-Z][a-z]+)*)\s*([Ss]y\.)?\s*(\d+[mg]?)" , section)
            for med_match in med_matches:
                medicine_name = med_match[0]
                route_or_strength = med_match[1] if len(med_match) > 1 else ""
                duration = med_match[2] if len(med_match) > 2 else ""
                
                # Create medication row
                med_row = MedicationRow(
                    serial_number=ExtractedField(value=str(len(medications) + 1)),
                    medicine=ExtractedField(value=medicine_name),
                    route=ExtractedField(value=route_or_strength if route_or_strength else ""),
                    m_qty=ExtractedField(value=""),
                    a_qty=ExtractedField(value=""),
                    e_qty=ExtractedField(value=""),
                    n_qty=ExtractedField(value=""),
                    af_bf=ExtractedField(value=""),
                    duration=ExtractedField(value=duration if duration else ""),
                    instructions=ExtractedField(value=""),
                )
                medications.append(med_row)
            break
    
    return medications


def extract_treatment_advised(text: str) -> list[MedicationRow]:
    """Extract treatment advised/medications from text (page 2)."""
    medications = []
    import re
    
    # Look for medication patterns in treatment advised section
    sections = re.split(r"TREATMENT ADVISED|DISCHARGE MEDICATIONS|MEDICATIONS", text, re.IGNORECASE)
    
    for section in sections:
        if "TREATMENT ADVISED" in section.upper() or "DISCHARGE MEDICATIONS" in section.upper() or "MEDICATIONS" in section.upper():
            med_matches = re.findall(r"([A-Z][a-z]+(?:\s+[A-Z][a-z]+)*)\s*([Ss]y\.)?\s*(\d+[mg]?)" , section)
            for med_match in med_matches:
                medicine_name = med_match[0]
                route_or_strength = med_match[1] if len(med_match) > 1 else ""
                duration = med_match[2] if len(med_match) > 2 else ""
                
                med_row = MedicationRow(
                    serial_number=ExtractedField(value=str(len(medications) + 1)),
                    medicine=ExtractedField(value=medicine_name),
                    route=ExtractedField(value=route_or_strength if route_or_strength else ""),
                    m_qty=ExtractedField(value=""),
                    a_qty=ExtractedField(value=""),
                    e_qty=ExtractedField(value=""),
                    n_qty=ExtractedField(value=""),
                    af_bf=ExtractedField(value=""),
                    duration=ExtractedField(value=duration if duration else ""),
                    instructions=ExtractedField(value=""),
                )
                medications.append(med_row)
            break
    
    return medications


def extract_follow_up_date(text: str) -> ExtractedField:
    """Extract follow-up date from text."""
    field = ExtractedField(status=ExtractionStatus.missing)
    import re
    matches = re.findall(r"FOLLOW UP DATE[:\s]+(\d{1,2}[/\-\]\d{2,4})", text)
    if matches:
        value = matches[0]
        field.value = value
        field.status = ExtractionStatus.confirmed
    return field


def extract_advice_on_follow_up(text: str) -> ExtractedField:
    """Extract advice on follow-up from text."""
    field = ExtractedField(status=ExtractionStatus.missing)
    import re
    matches = re.findall(r"ADVICE ON FOLLOW UP[:\n](.+?)(?=ADVICE AT DISCHARGE|INVESTIGATION ADVISED|$)", text, re.IGNORECASE | re.DOTALL)
    if matches:
        value = matches[0].strip()
        field.value = value
        field.status = ExtractionStatus.confirmed
    return field


def extract_investigation_advised_on_fu(text: str) -> ExtractedField:
    """Extract investigation advised on follow-up from text."""
    field = ExtractedField(status=ExtractionStatus.missing)
    import re
    matches = re.findall(r"INVESTIGATION ADVISED ON F/U[:\n](.+?)(?=ADVICE AT DISCHARGE|EMERGENCY|$)", text, re.IGNORECASE | re.DOTALL)
    if matches:
        value = matches[0].strip()
        field.value = value
        field.status = ExtractionStatus.confirmed
    return field


def extract_advice_at_discharge(text: str) -> ExtractedField:
    """Extract advice at discharge from text."""
    field = ExtractedField(status=ExtractionStatus.missing)
    import re
    matches = re.findall(r"ADVICE AT DISCHARGE[:\n](.+?)(?=EMERGENCY|DISCHARGE SUMMARY|FINALIZED|$)", text, re.IGNORECASE | re.DOTALL)
    if matches:
        value = matches[0].strip()
        field.value = value
        field.status = ExtractionStatus.confirmed
    return field


def extract_discharge_summary_finalized_by(text: str) -> ExtractedField:
    """Extract discharge summary finalized by from text."""
    field = ExtractedField(status=ExtractionStatus.missing)
    import re
    matches = re.findall(r"DISCHARGE SUMMARY FINALIZED BY[:\n](.+?)(?:\n|$)", text, re.IGNORECASE)
    if matches:
        value = matches[0].strip()
        field.value = value
        field.status = ExtractionStatus.confirmed
    return field


def extract_emergency_instructions(text: str) -> ExtractedField:
    """Extract emergency instructions from text."""
    field = ExtractedField(status=ExtractionStatus.missing)
    import re
    matches = re.findall(r"EMERGENCY MEDICAL ATTENTION[:\n](.+?)(?=EMERGENCY CONTACT|$)", text, re.IGNORECASE | re.DOTALL)
    if matches:
        value = matches[0].strip()
        field.value = value
        field.status = ExtractionStatus.confirmed
    return field


def extract_emergency_contact(text: str) -> ExtractedField:
    """Extract emergency contact from text."""
    field = ExtractedField(status=ExtractionStatus.missing)
    import re
    matches = re.findall(r"EMERGENCY CONTACT[:\s]+(\S+)", text)
    if matches:
        value = matches[0]
        field.value = value
        field.status = ExtractionStatus.confirmed
    # Also try phone number pattern
    if field.status == ExtractionStatus.missing:
        matches2 = re.findall(r"9\d{9}", text)  # Indian phone numbers
        if matches2:
            value = matches2[0]
            field.value = value
            field.status = ExtractionStatus.confirmed
    return field


def extract_hindi_instructions(text: str) -> ExtractedField:
    """Extract Hindi instructions from text."""
    field = ExtractedField(status=ExtractionStatus.missing)
    import re
    # Look for Hindi text or "निर्देश" 
    if re.search(r'[\u0900-\u097F]', text):
        # Has Hindi characters
        matches = re.findall(r"निर्देश[:\n](.+?)(?=$)", text, re.DOTALL)
        if matches:
            value = matches[0].strip()
            field.value = value
            field.status = ExtractionStatus.confirmed
    return field


def map_extraction_result(result: DocumentExtractionResult) -> DischargeSummaryExtraction:
    """Map a DocumentExtractionResult to a DischargeSummaryExtraction schema.
    
    This is the core mapping function that converts raw PDF-extracted text
    into the structured extraction schema with proper evidence tracking.
    """
    
    # Get full text from all pages
    full_text = result.full_text
    
    # Determine page numbers for each section
    # Page 1: Patient details + clinical summary
    # Page 2: Treatment advised, follow-up, advice
    # Page 3: Authorization areas
    
    page_texts = {}
    for page in result.pages:
        page_texts[page.page_number] = page.text or ""
    
    # Combine text from all pages, preserving page references
    combined_text = full_text
    
    # ---- Page 1: Patient Details and Clinical Summary ----
    
    # Patient details
    uhid = extract_uhid(combined_text)
    ipd_number = extract_ipd_number(combined_text)
    patient_name = extract_patient_name(combined_text)
    address = extract_address(combined_text)
    age = extract_age(combined_text)
    gender = extract_gender(combined_text)
    treating_consultant = extract_treating_consultant(combined_text)
    referring_doctor = extract_referring_doctor(combined_text)
    tpa = extract_tpa(combined_text)
    insurance = extract_insurance(combined_text)
    admission_date = extract_admission_date(combined_text)
    discharge_date = extract_discharge_date(combined_text)
    
    # Clinical summary
    chief_complaints = extract_chief_complaints(combined_text)
    condition_at_discharge = extract_condition_at_discharge(combined_text)
    diagnosis = extract_diagnosis(combined_text)
    investigation = extract_investigation(combined_text)
    treatment_given = extract_treatment_given(combined_text)
    
    # Build page 1 data
    page1_patient_details = Page1Data.PatientDetails(
        uhid=uhid,
        ipd_number=ipd_number,
        patient_name=patient_name,
        address=address,
        age=age,
        gender=gender,
        treating_consultant=treating_consultant,
        referring_doctor=referring_doctor,
        tpa=tpa,
        insurance=insurance,
        admission_date=admission_date,
        discharge_date=discharge_date,
    )
    
    page1_clinical_summary = Page1Data.ClinicalSummary(
        chief_complaints=chief_complaints,
        condition_at_discharge=condition_at_discharge,
        diagnosis=diagnosis,
        investigation=investigation,
        treatment_given=treatment_given,
    )
    
    page1_data = Page1Data(patient_details=page1_patient_details, clinical_summary=page1_clinical_summary)
    
    # ---- Page 2: Treatment Advised, Follow-up, and Advice ----
    
    treatment_advised = extract_treatment_advised(combined_text)
    follow_up_date = extract_follow_up_date(combined_text)
    advice_on_follow_up = extract_advice_on_follow_up(combined_text)
    investigation_advised_on_fu = extract_investigation_advised_on_fu(combined_text)
    advice_at_discharge = extract_advice_at_discharge(combined_text)
    discharge_summary_finalized_by = extract_discharge_summary_finalized_by(combined_text)
    emergency_instructions = extract_emergency_instructions(combined_text)
    emergency_contact = extract_emergency_contact(combined_text)
    hindi_instructions = extract_hindi_instructions(combined_text)
    
    # Build page 2 data
    page2_data = type('Page2Data', (), {})()  # placeholder - will use dict-like access
    
    # ---- Build the complete extraction ----
    
    # Create the extraction with proper evidence tracking
    from app.services.ai.extraction_schema import (
        DischargeSummaryExtraction,
        ExtractionStatus,
        Evidence as EvidenceModel,
    )
    
    # Build evidence for each field from source references
    def make_evidence_from_page(page_number: int, source_text: str, method: str = "native") -> Evidence:
        return Evidence(
            source_page=page_number,
            source_text=source_text[:200] if source_text else "",  # truncate for evidence
            confidence=85,  # default confidence
            extraction_method=method,
        )
    
    # Extract evidence from page-level sources
    page1_evidence = {}
    page2_evidence = {}
    
    for page in result.pages:
        page_num = page.page_number
        page_text = page.text or ""
        
        if page_num == 1:
            # Page 1 evidence
            if page_text:
                page1_evidence['full_text'] = make_evidence_from_page(page_num, page_text, 
                    "ocr" if page.ocr_applied else "native")
        elif page_num == 2:
            if page_text:
                page2_evidence['full_text'] = make_evidence_from_page(page_num, page_text,
                    "ocr" if page.ocr_applied else "native")
    
    # Build the discharge summary extraction
    extraction = DischargeSummaryExtraction(
        source_document_pages=result.page_count,
        extraction_timestamp=result.extraction_timestamp if hasattr(result, 'extraction_timestamp') else __import__('datetime').datetime.utcnow(),
        extraction_model="pyMuPDF_Tesseract",  # Our deterministic extraction model
        
        # Page-by-page data
        page1=page1_data,
        page2=type('Page2Data', (), {})(),  # Will be populated below
        page3=type('Page3Data', (), {})(),  # Page 3 is mostly static
        
        # Global metadata
        global_warnings=["Extraction performed via deterministic Python mapper"],
        missing_critical_fields=[],
    )
    
    # Now populate page2 with the extracted data
    # We need to set the fields on the page2 data object
    # Since Page2Data is a Pydantic model, we'll create it properly
    
    # Rebuild with proper page2 data
    from app.services.ai.extraction_schema import Page2Data
    
    page2_fields = Page2Data(
        treatment_advised=treatment_advised,
        follow_up_date=follow_up_date,
        advice_on_follow_up=advice_on_follow_up,
        investigation_advised_on_fu=investigation_advised_on_fu,
        advice_at_discharge=advice_at_discharge,
        discharge_summary_finalized_by=discharge_summary_finalized_by,
        emergency_instructions=emergency_instructions,
        emergency_contact=emergency_contact,
        hindi_instructions=hindi_instructions,
    )
    
    # Update the extraction with proper page2
    extraction.page2 = page2_fields
    
    # Update missing critical fields list
    # Check for critical missing fields
    critical_missing = []
    
    if page1_patient_details.patient_name.status == ExtractionStatus.missing:
        critical_missing.append("patient name")
    if page1_patient_details.uhid.status == ExtractionStatus.missing:
        critical_missing.append("UHID")
    if page1_patient_details.ipd_number.status == ExtractionStatus.missing:
        critical_missing.append("IPD number")
    if admission_date.status == ExtractionStatus.missing:
        critical_missing.append("admission date")
    if discharge_date.status == ExtractionStatus.missing:
        critical_missing.append("discharge date")
    if diagnosis.status == ExtractionStatus.missing:
        critical_missing.append("diagnosis")
    if not treatment_given and not treatment_advised:
        critical_missing.append("medications")
    
    extraction.missing_critical_fields = critical_missing
    
    return extraction


def create_extraction_from_result(result: DocumentExtractionResult) -> DischargeSummaryExtraction:
    """Create a DischargeSummaryExtraction from a DocumentExtractionResult.
    
    This is the main entry point for mapping extraction results to the
    structured schema used by the pipeline.
    """
    return map_extraction_result(result)