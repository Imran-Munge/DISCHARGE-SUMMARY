"""Tests for the discharge summary extraction and PDF generation pipeline."""

from __future__ import annotations

import pytest
from uuid import uuid4

from app.services.ai.extraction_schema import (
    DischargeSummaryExtraction,
    ExtractionStatus,
    Evidence,
    ExtractedField,
    MedicationRow,
    Page1Data,
    Page2Data,
    Page3Data,
    PatientDetails,
    ClinicalSummary,
    PDFTemplateData,
)
from app.services.pdf_template import create_pdf_template


class TestExtractionSchema:
    """Test the extraction schema models."""

    def test_medication_row_creation(self):
        """Test creating a medication row with all fields."""
        row = MedicationRow(
            serial_number=ExtractedField(value="1", status="confirmed"),
            medicine=ExtractedField(value="MAGNEX FORTE 1.5GM", status="confirmed"),
            route=ExtractedField(value="IV", status="confirmed"),
            m_qty=ExtractedField(value="1", status="confirmed"),
            a_qty=ExtractedField(value="0", status="confirmed"),
            e_qty=ExtractedField(value="0", status="confirmed"),
            n_qty=ExtractedField(value="0", status="confirmed"),
            af_bf=ExtractedField(value="—", status="confirmed"),
            duration=ExtractedField(value="5 Days", status="confirmed"),
            instructions=ExtractedField(value="", status="confirmed"),
        )
        assert row.serial_number.value == "1"
        assert row.medicine.value == "MAGNEX FORTE 1.5GM"
        assert row.route.value == "IV"

    def test_evidence_tracking(self):
        """Test evidence tracking for extracted fields."""
        evidence = Evidence(
            source_page=1,
            source_text="Name of Patient: Miss. INSHA ARIF MUNGE",
            confidence=95,
            extraction_method="text",
        )
        field = ExtractedField(
            value="Miss. INSHA ARIF MUNGE",
            status="confirmed",
            evidence=[evidence],
        )
        assert field.value == "Miss. INSHA ARIF MUNGE"
        assert field.status == "confirmed"
        assert len(field.evidence) == 1
        assert field.evidence[0].source_page == 1
        assert field.evidence[0].confidence == 95

    def test_page1_data_structure(self):
        """Test page 1 data structure."""
        page1 = Page1Data(
            patient_details=PatientDetails(
                uhid=ExtractedField(value="7026-2027/210108", status="confirmed"),
                ipd_number=ExtractedField(value="", status="missing"),
                patient_name=ExtractedField(value="Miss. INSHA ARIF MUNGE", status="confirmed"),
                address=ExtractedField(value="A 304 ROSE APT PLOT NO 29 SECTOR 29 ULWE", status="confirmed"),
                age=ExtractedField(value="32", status="confirmed"),
                gender=ExtractedField(value="Female", status="confirmed"),
                treating_consultant=ExtractedField(value="DR.KAPIL CHAWARE", status="confirmed"),
                referring_doctor=ExtractedField(value="DR ANIKET PATIL", status="confirmed"),
                tpa=ExtractedField(value="Family Health Plan Insurance TPA Limited", status="confirmed"),
                insurance=ExtractedField(value="", status="missing"),
                admission_date=ExtractedField(value="22-09-2025", status="confirmed"),
                admission_time=ExtractedField(value="04:41 PM", status="confirmed"),
                discharge_date=ExtractedField(value="26-09-2025", status="confirmed"),
                discharge_time=ExtractedField(value="11:04 AM", status="confirmed"),
            ),
            clinical_summary=ClinicalSummary(
                chief_complaints=ExtractedField(
                    value="HIGH GRADE FEVER, RIGHT EARACHE, COUGHING WITH EXPECTORATION, GEN WEAKNESS WITH ABDOMINAL PAIN",
                    status="confirmed"
                ),
                condition_at_discharge=ExtractedField(
                    value="PATIENT IS CLINICALLY AND HAEMODYNAMICALLY STABLE",
                    status="confirmed"
                ),
                diagnosis=ExtractedField(
                    value="ENTERIC FEVER WITH LEUCOCYTOSIS WITH LRTI",
                    status="confirmed"
                ),
                investigation=ExtractedField(
                    value="ALL NECESSARY INVESTIGATIONS DONE AND ATTACHED WITH FILE",
                    status="confirmed"
                ),
                treatment_given=[
                    MedicationRow(
                        serial_number=ExtractedField(value="1", status="confirmed"),
                        medicine=ExtractedField(value="MAGNEX FORTE 1.5GM", status="confirmed"),
                        route=ExtractedField(value="IV", status="confirmed"),
                        m_qty=ExtractedField(value="1", status="confirmed"),
                        a_qty=ExtractedField(value="0", status="confirmed"),
                        e_qty=ExtractedField(value="0", status="confirmed"),
                        n_qty=ExtractedField(value="0", status="confirmed"),
                        af_bf=ExtractedField(value="—", status="confirmed"),
                        duration=ExtractedField(value="5 Days", status="confirmed"),
                        instructions=ExtractedField(value="", status="confirmed"),
                    ),
                    MedicationRow(
                        serial_number=ExtractedField(value="2", status="confirmed"),
                        medicine=ExtractedField(value="SINTESSOM 40MG", status="confirmed"),
                        route=ExtractedField(value="IV", status="confirmed"),
                        m_qty=ExtractedField(value="1", status="confirmed"),
                        a_qty=ExtractedField(value="0", status="confirmed"),
                        e_qty=ExtractedField(value="0", status="confirmed"),
                        n_qty=ExtractedField(value="0", status="confirmed"),
                        af_bf=ExtractedField(value="—", status="confirmed"),
                        duration=ExtractedField(value="5 Days", status="confirmed"),
                        instructions=ExtractedField(value="", status="confirmed"),
                    ),
                ],
            ),
        )
        assert page1.patient_details.patient_name.value == "Miss. INSHA ARIF MUNGE"
        assert len(page1.clinical_summary.treatment_given) == 2

    def test_complete_extraction_validation(self):
        """Test complete extraction with validation."""
        extraction = DischargeSummaryExtraction(
            source_document_pages=3,
            extraction_model="claude-3-5-sonnet-20241022",
            page1=Page1Data(
                patient_details=PatientDetails(
                    uhid=ExtractedField(value="7026-2027/210108", status="confirmed"),
                    patient_name=ExtractedField(value="Miss. INSHA ARIF MUNGE", status="confirmed"),
                ),
                clinical_summary=ClinicalSummary(
                    diagnosis=ExtractedField(value="ENTERIC FEVER", status="confirmed"),
                ),
            ),
            page2=Page2Data(
                follow_up_date=ExtractedField(value="01-10-2025", status="confirmed"),
            ),
            page3=Page3Data(),
        )

        warnings = extraction.validate_completeness()
        # Should have warnings for missing IPD, address, etc.
        assert len(warnings) > 0
        assert any("IPD" in w for w in warnings)

    def test_pdf_template_data_conversion(self):
        """Test conversion from extraction to PDF template data."""
        extraction = DischargeSummaryExtraction(
            source_document_pages=3,
            extraction_model="claude-3-5-sonnet-20241022",
            page1=Page1Data(
                patient_details=PatientDetails(
                    uhid=ExtractedField(value="7026-2027/210108", status="confirmed"),
                    ipd_number=ExtractedField(value="IPD12345", status="confirmed"),
                    patient_name=ExtractedField(value="Miss. INSHA ARIF MUNGE", status="confirmed"),
                    address=ExtractedField(value="A 304 ROSE APT", status="confirmed"),
                    age=ExtractedField(value="32", status="confirmed"),
                    gender=ExtractedField(value="Female", status="confirmed"),
                    treating_consultant=ExtractedField(value="DR.KAPIL CHAWARE", status="confirmed"),
                    referring_doctor=ExtractedField(value="DR ANIKET PATIL", status="confirmed"),
                    tpa=ExtractedField(value="Family Health Plan", status="confirmed"),
                    insurance=ExtractedField(value="", status="missing"),
                    admission_date=ExtractedField(value="22-09-2025", status="confirmed"),
                    admission_time=ExtractedField(value="04:41 PM", status="confirmed"),
                    discharge_date=ExtractedField(value="26-09-2025", status="confirmed"),
                    discharge_time=ExtractedField(value="11:04 AM", status="confirmed"),
                ),
                clinical_summary=ClinicalSummary(
                    chief_complaints=ExtractedField(value="FEVER, EARACHE", status="confirmed"),
                    condition_at_discharge=ExtractedField(value="STABLE", status="confirmed"),
                    diagnosis=ExtractedField(value="ENTERIC FEVER", status="confirmed"),
                    investigation=ExtractedField(value="ALL DONE", status="confirmed"),
                    treatment_given=[
                        MedicationRow(
                            serial_number=ExtractedField(value="1", status="confirmed"),
                            medicine=ExtractedField(value="MAGNEX FORTE 1.5GM", status="confirmed"),
                            route=ExtractedField(value="IV", status="confirmed"),
                            m_qty=ExtractedField(value="1", status="confirmed"),
                            a_qty=ExtractedField(value="0", status="confirmed"),
                            e_qty=ExtractedField(value="0", status="confirmed"),
                            n_qty=ExtractedField(value="0", status="confirmed"),
                            af_bf=ExtractedField(value="AF", status="confirmed"),
                            duration=ExtractedField(value="5 Days", status="confirmed"),
                            instructions=ExtractedField(value="", status="confirmed"),
                        ),
                    ],
                ),
            ),
            page2=Page2Data(
                treatment_advised=[
                    MedicationRow(
                        serial_number=ExtractedField(value="1", status="confirmed"),
                        medicine=ExtractedField(value="TAB.PANTAPRAZOLE", status="confirmed"),
                        route=ExtractedField(value="PO", status="confirmed"),
                        m_qty=ExtractedField(value="1", status="confirmed"),
                        a_qty=ExtractedField(value="0", status="confirmed"),
                        e_qty=ExtractedField(value="0", status="confirmed"),
                        n_qty=ExtractedField(value="0", status="confirmed"),
                        af_bf=ExtractedField(value="BF", status="confirmed"),
                        duration=ExtractedField(value="5 Days", status="confirmed"),
                        instructions=ExtractedField(value="", status="confirmed"),
                    ),
                ],
                follow_up_date=ExtractedField(value="01-10-2025", status="confirmed"),
                advice_on_follow_up=ExtractedField(value="F/UP AFTER 5 DAYS", status="confirmed"),
                investigation_advised_on_fu=ExtractedField(value="—", status="confirmed"),
                advice_at_discharge=ExtractedField(value="DRINK PLENTY OF WATER", status="confirmed"),
                discharge_summary_finalized_by=ExtractedField(value="DR.KAPIL CHAWARE", status="confirmed"),
                emergency_instructions=ExtractedField(value="CONTACT HOSPITAL", status="confirmed"),
                emergency_contact=ExtractedField(value="9004070463", status="confirmed"),
                hindi_instructions=ExtractedField(value="पानी पिएं", status="confirmed"),
            ),
            page3=Page3Data(),
        )

        template_data = PDFTemplateData.from_extraction(extraction)

        assert template_data.uhid == "7026-2027/210108"
        assert template_data.patient_name == "Miss. INSHA ARIF MUNGE"
        assert template_data.diagnosis == "ENTERIC FEVER"
        assert len(template_data.treatment_given) == 1
        assert len(template_data.treatment_advised) == 1
        assert template_data.follow_up_date == "01-10-2025"
        assert template_data.hindi_instructions == "पानी पिएं"


class TestPDFTemplate:
    """Test PDF template generation."""

    def test_pdf_generation_basic(self):
        """Test basic PDF generation with minimal data."""
        data = PDFTemplateData(
            patient_name="Test Patient",
            uhid="UHID123",
            ipd_number="IPD456",
            age="30",
            gender="Male",
            diagnosis="TEST DIAGNOSIS",
        )

        pdf_bytes = create_pdf_template(data)
        assert pdf_bytes is not None
        assert len(pdf_bytes) > 0
        assert pdf_bytes.startswith(b'%PDF')

    def test_pdf_generation_full(self):
        """Test PDF generation with full data matching reference."""
        data = PDFTemplateData(
            hospital_name="The Millennium Multispeciality Hospital & Diagnostic Center",
            hospital_address="9, Ulwe, Navi Mumbai, Maharashtra - 410206",
            hospital_phone="9004070463",
            uhid="7026-2027/210108",
            ipd_number="IPD12345",
            patient_name="Miss. INSHA ARIF MUNGE",
            address="A 304 ROSE APT PLOT NO 29 SECTOR 29 ULWE",
            age="32",
            gender="Female",
            treating_consultant="DR.KAPIL CHAWARE",
            referring_doctor="DR ANIKET PATIL",
            tpa="Family Health Plan Insurance TPA Limited",
            insurance="",
            admission_date="22-09-2025",
            admission_time="04:41 PM",
            discharge_date="26-09-2025",
            discharge_time="11:04 AM",
            chief_complaints="HIGH GRADE FEVER\nRIGHT EARACHE\nCOUGHING WITH EXPECTORATION\nGEN WEAKNESS WITH ABDOMINAL PAIN",
            condition_at_discharge="PATIENT IS CLINICALLY AND HAEMODYNAMICALLY STABLE",
            diagnosis="ENTERIC FEVER WITH LEUCOCYTOSIS WITH LRTI",
            investigation="ALL NECESSARY INVESTIGATIONS DONE AND ATTACHED WITH FILE",
            treatment_given=[
                {
                    "serial_number": "1",
                    "medicine": "MAGNEX FORTE 1.5GM",
                    "route": "IV",
                    "m_qty": "1",
                    "a_qty": "0",
                    "e_qty": "0",
                    "n_qty": "0",
                    "af_bf": "—",
                    "duration": "5 Days",
                    "instructions": "",
                },
                {
                    "serial_number": "2",
                    "medicine": "SINTESSOM 40MG",
                    "route": "IV",
                    "m_qty": "1",
                    "a_qty": "0",
                    "e_qty": "0",
                    "n_qty": "0",
                    "af_bf": "—",
                    "duration": "5 Days",
                    "instructions": "",
                },
                {
                    "serial_number": "3",
                    "medicine": "ONDANSETRON 4MG",
                    "route": "IV",
                    "m_qty": "1",
                    "a_qty": "0",
                    "e_qty": "0",
                    "n_qty": "0",
                    "af_bf": "—",
                    "duration": "5 Days",
                    "instructions": "",
                },
                {
                    "serial_number": "4",
                    "medicine": "INJ PCM 1GM",
                    "route": "IV",
                    "m_qty": "1",
                    "a_qty": "0",
                    "e_qty": "0",
                    "n_qty": "0",
                    "af_bf": "—",
                    "duration": "5 Days",
                    "instructions": "",
                },
                {
                    "serial_number": "5",
                    "medicine": "IV NS/RL + INJ MVI",
                    "route": "IV",
                    "m_qty": "80 ML/HR",
                    "a_qty": "—",
                    "e_qty": "—",
                    "n_qty": "—",
                    "af_bf": "—",
                    "duration": "5 Days",
                    "instructions": "",
                },
                {
                    "serial_number": "6",
                    "medicine": "SYP MUCAINE GEL",
                    "route": "PO",
                    "m_qty": "1",
                    "a_qty": "1",
                    "e_qty": "1",
                    "n_qty": "1",
                    "af_bf": "AF",
                    "duration": "5 Days",
                    "instructions": "",
                },
            ],
            treatment_advised=[
                {
                    "serial_number": "1",
                    "medicine": "SYP MUCAINE GEL 10ML",
                    "route": "PO",
                    "m_qty": "1",
                    "a_qty": "0",
                    "e_qty": "1",
                    "n_qty": "0",
                    "af_bf": "AF",
                    "duration": "5 Days",
                    "instructions": "",
                },
                {
                    "serial_number": "2",
                    "medicine": "SYP BRONCHOSIP 10ML",
                    "route": "PO",
                    "m_qty": "1",
                    "a_qty": "0",
                    "e_qty": "1",
                    "n_qty": "0",
                    "af_bf": "AF",
                    "duration": "5 Days",
                    "instructions": "",
                },
                {
                    "serial_number": "3",
                    "medicine": "CLEAR WAX EAR DROP",
                    "route": "EAR",
                    "m_qty": "2",
                    "a_qty": "0",
                    "e_qty": "0",
                    "n_qty": "0",
                    "af_bf": "—",
                    "duration": "5 Days",
                    "instructions": "",
                },
                {
                    "serial_number": "4",
                    "medicine": "TAB.PANTAPRAZOLE",
                    "route": "PO",
                    "m_qty": "1",
                    "a_qty": "0",
                    "e_qty": "0",
                    "n_qty": "0",
                    "af_bf": "BF",
                    "duration": "5 Days",
                    "instructions": "",
                },
                {
                    "serial_number": "5",
                    "medicine": "TAB.GUDCEF 200",
                    "route": "PO",
                    "m_qty": "1",
                    "a_qty": "0",
                    "e_qty": "1",
                    "n_qty": "0",
                    "af_bf": "AF",
                    "duration": "5 Days",
                    "instructions": "",
                },
                {
                    "serial_number": "6",
                    "medicine": "TAB FEXAIR M",
                    "route": "PO",
                    "m_qty": "1",
                    "a_qty": "0",
                    "e_qty": "0",
                    "n_qty": "0",
                    "af_bf": "AF",
                    "duration": "5 Days",
                    "instructions": "",
                },
            ],
            follow_up_date="01-10-2025",
            advice_on_follow_up="F/UP AFTER 5 DAYS IN OPD WITH PRIOR APPOINTMENT",
            investigation_advised_on_fu="—",
            advice_at_discharge="DRINK PLENTY OF WATER\nAVOID OUTSIDE FOOD\nHAVE HEALTHY PROTEIN RICH DIET",
            discharge_summary_finalized_by="DR.KAPIL CHAWARE",
            emergency_instructions="IN CASE OF ANY EMERGENCY PLEASE CONTACT THE HOSPITAL IMMEDIATELY",
            emergency_contact="9004070463",
            hindi_instructions="पानी पिएं, बाहर का खाना न खाएं, स्वस्थ प्रोटीन युक्त आहार लें",
        )

        pdf_bytes = create_pdf_template(data)
        assert pdf_bytes is not None
        assert len(pdf_bytes) > 5000  # Should be a substantial PDF
        assert pdf_bytes.startswith(b'%PDF')

        # Save for visual inspection
        with open('/tmp/test_discharge_summary.pdf', 'wb') as f:
            f.write(pdf_bytes)
        print(f"Generated PDF saved to /tmp/test_discharge_summary.pdf ({len(pdf_bytes)} bytes)")


if __name__ == "__main__":
    pytest.main([__file__, "-v"])