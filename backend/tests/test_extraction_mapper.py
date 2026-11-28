from __future__ import annotations

from pathlib import Path
from uuid import uuid4

import pytest

from app.services.ai.contracts import EncounterContext, EvidenceSourceInfo, SourceArtifact
from app.services.ai.document_extractor import DocumentExtractorService
from app.services.ai.extraction_contracts import (
    DocumentExtractionResult,
    PageExtraction,
)
from app.services.ai.extraction_mapper import map_extraction_result
from app.services.ai.generation_service import GenerationService
from app.services.ai.normalization_service import MockNormalizationService
from app.services.ai.validation_service import ValidationService


FIXTURE_PATH = (
    Path(__file__).resolve().parents[1]
    / "local_test_data"
    / "Khan_Maaz_Fictional_Hospital_Case_Report.pdf"
)


def _result_from_text(text: str) -> DocumentExtractionResult:
    upload_id = uuid4()
    page = PageExtraction(
        page_number=1,
        text=text,
        source_reference=f"upload:{upload_id}#page:1",
    )
    return DocumentExtractionResult(
        upload_id=upload_id,
        filename="synthetic.pdf",
        content_type="application/pdf",
        status="success",
        pages=[page],
        full_text=text,
        page_count=1,
    )


@pytest.mark.skipif(
    not FIXTURE_PATH.is_file(),
    reason="local fictional PDF fixture is not present",
)
def test_supplied_pdf_maps_demographics_dates_diagnosis_and_medications():
    upload_id = uuid4()
    result = DocumentExtractorService().extract(
        upload_id=upload_id,
        filename=FIXTURE_PATH.name,
        content_type="application/pdf",
        body=FIXTURE_PATH.read_bytes(),
    )
    extraction = map_extraction_result(result)

    patient = extraction.page1.patient_details
    assert result.status == "success"
    assert result.page_count == 2
    assert [page.ocr_applied for page in result.pages] == [False, False]
    assert patient.age.value == "42"
    assert patient.gender.value == "Male"
    assert patient.uhid.value == "SIM-26-004817"
    assert patient.admission_date.value == "03 November 2026"
    assert patient.admission_time.value == "09:40"
    assert patient.discharge_date.value == "07 November 2026"
    assert patient.discharge_time.value == "11:30"
    for field in (
        patient.uhid,
        patient.patient_name,
        patient.age,
        patient.gender,
        patient.admission_date,
        patient.admission_time,
        patient.discharge_date,
        patient.discharge_time,
    ):
        assert field.evidence
        assert all(evidence.source_page == 1 for evidence in field.evidence)
        assert all(
            evidence.source_text in result.pages[0].text
            for evidence in field.evidence
        )

    diagnosis = extraction.page1.clinical_summary.diagnosis
    assert diagnosis.value == "community-acquired lower respiratory tract infection"
    assert diagnosis.status == "uncertain"
    assert "Provisional diagnosis" in diagnosis.warnings[0]
    assert len(diagnosis.evidence) == 1
    assert diagnosis.evidence[0].source_page == 1
    assert "provisional diagnosis of" in diagnosis.evidence[0].source_text.lower()
    assert "observations" not in diagnosis.value.lower()
    assert "test objectives" not in diagnosis.value.lower()

    given = extraction.page1.clinical_summary.treatment_given
    assert [row.medicine.value for row in given] == [
        "Paracetamol 500 mg tablet",
        "Amoxicillin-clavulanate 625 mg tablet",
        "Pantoprazole 40 mg tablet",
        "Ambroxol 30 mg tablet",
        "Normal saline 0.9% infusion",
    ]
    assert [row.duration.value for row in given] == [
        "Up to 3 days",
        "5 days",
        "5 days",
        "5 days",
        "Inpatient only",
    ]
    assert [row.route.value for row in given] == ["oral", "oral", "oral", "oral", "IV"]
    assert "Every 8 hours as needed for fever" in given[0].instructions.value
    for row in given:
        for field in (row.medicine, row.route, row.duration, row.instructions):
            assert field.value
            assert field.evidence
            assert all(evidence.source_page == 2 for evidence in field.evidence)
            assert all(
                evidence.source_text in result.pages[1].text
                for evidence in field.evidence
            )
        assert not any(
            phrase in " ".join(
                filter(None, (row.medicine.value, row.instructions.value))
            ).lower()
            for phrase in ("not prescriptions", "test objectives", "not medical advice")
        )

    advised = extraction.page2.treatment_advised
    assert [row.medicine.value for row in advised] == [
        "Amoxicillin-clavulanate 625 mg tablet",
        "paracetamol 500 mg tablet",
        "pantoprazole 40 mg tablet",
    ]
    follow_up = extraction.page2.advice_on_follow_up
    assert follow_up.value.startswith(
        "Review in the General Medicine outpatient clinic after 5 days"
    )
    assert follow_up.evidence
    assert all(evidence.source_page == 2 for evidence in follow_up.evidence)
    assert all(
        evidence.source_text in result.pages[1].text
        for evidence in follow_up.evidence
    )
    for row in advised:
        for field in (row.medicine, row.route, row.instructions):
            assert field.value
            assert field.evidence
            assert all(evidence.source_page == 2 for evidence in field.evidence)
            assert all(
                evidence.source_text in result.pages[1].text
                for evidence in field.evidence
            )
        assert "test objectives" not in row.instructions.value.lower()
        assert "not medical advice" not in row.instructions.value.lower()

    assert "_native_text_spans" not in result.pages[0].model_dump()


@pytest.mark.skipif(
    not FIXTURE_PATH.is_file(),
    reason="local fictional PDF fixture is not present",
)
def test_supplied_pdf_mapping_flows_through_normalization_and_validation():
    upload_id = uuid4()
    extraction_result = DocumentExtractorService().extract(
        upload_id=upload_id,
        filename=FIXTURE_PATH.name,
        content_type="application/pdf",
        body=FIXTURE_PATH.read_bytes(),
    )
    mapped = map_extraction_result(extraction_result)
    artifact = SourceArtifact(
        upload_id=upload_id,
        kind="document",
        filename=FIXTURE_PATH.name,
        content_type="application/pdf",
        status="clean",
        source_reference=f"upload:{upload_id}",
    )
    context = EncounterContext(
        tenant_id=uuid4(),
        encounter_id=uuid4(),
        patient_id=uuid4(),
        encounter_number="LOCAL-TEST",
        template_type="standard",
        artifacts=[artifact],
        document_page_sources={
            upload_id: [
                (page.source_reference, page.text)
                for page in extraction_result.pages
            ]
        },
        document_evidence_sources={
            upload_id: [
                EvidenceSourceInfo(
                    source_reference=page.source_reference,
                    text=page.text,
                    evidence_source="ocr" if page.ocr_applied else "native",
                    page_number=page.page_number,
                )
                for page in extraction_result.pages
            ]
        },
        mapped_document_extractions={upload_id: mapped},
    )

    normalized = MockNormalizationService().normalize(context)
    patient = normalized.data.patient_demographics

    assert patient.name.selected_value == "Khan Maaz"
    assert patient.date_of_birth.selected_value == "18 March 1984"
    assert patient.medical_record_number.selected_value == "SIM-26-004817"
    assert patient.gender.selected_value == "male"
    assert normalized.data.encounter_dates.admission_date.selected_value == "03 November 2026"
    assert normalized.data.encounter_dates.discharge_date.selected_value == "07 November 2026"
    assert len(normalized.data.diagnoses) == 1
    assert normalized.data.diagnoses[0].name.selected_value == (
        "community-acquired lower respiratory tract infection"
    )
    assert normalized.data.diagnoses[0].name.negation == "uncertain"
    assert len(normalized.data.medications) == 3
    assert [med.name.selected_value for med in normalized.data.medications] == [
        "Amoxicillin-clavulanate 625 mg tablet",
        "paracetamol 500 mg tablet",
        "pantoprazole 40 mg tablet",
    ]
    assert len(normalized.data.follow_up) == 1
    assert normalized.data.follow_up[0].text.selected_value.startswith(
        "Review in the General Medicine outpatient clinic after 5 days"
    )
    assert not any(
        "status: no known drug" in allergy.allergen.selected_value.lower()
        for allergy in normalized.data.allergies
        if allergy.allergen.selected_value
    )
    assert any(
        finding.system == "respiratory"
        and "scattered crackles at the right lower zone"
        in finding.finding.selected_value.lower()
        for finding in normalized.data.examination_findings
        if finding.finding.selected_value
    )
    assert any(
        item.name.selected_value == "Chest X-ray"
        and "patchy right lower-zone air-space opacity"
        in item.result.selected_value.lower()
        for item in normalized.data.investigations
        if item.name.selected_value and item.result.selected_value
    )
    history_texts = [
        item.text.selected_value
        for item in normalized.data.history
        if item.text.selected_value
    ]
    assert len(history_texts) == 2
    assert any("No known chronic illnesses" in item for item in history_texts)
    assert any("No prior surgery was reported" in item for item in history_texts)
    assert all(
        evidence.supporting_text in extraction_result.pages[evidence.page_number - 1].text
        for diagnosis in normalized.data.diagnoses
        for evidence in diagnosis.name.evidence_references
    )
    assert all(
        evidence.supporting_text in extraction_result.pages[evidence.page_number - 1].text
        for medication in normalized.data.medications
        for evidence in medication.name.evidence_references
    )

    generation = GenerationService().generate(normalized)
    diagnosis_section = generation.draft.sections["final_diagnosis"]
    validation = ValidationService().validate(normalized, generation)

    assert generation.draft.status == "draft"
    assert generation.draft.requires_clinician_review is True
    assert "Provisional diagnosis (unconfirmed)" in diagnosis_section.text
    assert "No confirmed final diagnosis documented." in diagnosis_section.text
    assert not generation.draft.sections["clinical_history"].missing_information
    assert "No known chronic illnesses" in generation.draft.sections[
        "clinical_history"
    ].text
    assert validation.can_proceed_to_review is False
    assert any(issue.field == "final_diagnosis" for issue in validation.issues)


def test_text_only_mapping_keeps_label_boundaries_and_date_formats():
    text = (
        "Page 1\n"
        "Patient name: Example Patient\n"
        "Patient number: TEST-1001\n"
        "Age / sex: 42 years / Female\n"
        "Admission date: 03/11/2026, 09:40 AM\n"
        "Discharge date: 07 November 2026 11:30 AM\n"
        "Final diagnosis: Community-acquired pneumonia\n"
    )
    extraction = map_extraction_result(_result_from_text(text))

    patient = extraction.page1.patient_details
    assert patient.uhid.value == "TEST-1001"
    assert patient.patient_name.value == "Example Patient"
    assert patient.age.value == "42"
    assert patient.gender.value == "Female"
    assert patient.admission_date.value == "03/11/2026"
    assert patient.admission_time.value == "09:40 AM"
    assert patient.discharge_date.value == "07 November 2026"
    assert patient.discharge_time.value == "11:30 AM"
    assert (
        extraction.page1.clinical_summary.diagnosis.value
        == "Community-acquired pneumonia"
    )
    assert extraction.page1.clinical_summary.diagnosis.status == "confirmed"
    assert patient.age.evidence[0].source_page == 1


def test_final_diagnosis_takes_precedence_over_provisional_text():
    text = (
        "Provisional diagnosis of bronchitis.\n"
        "Final diagnosis: Viral bronchitis\n"
    )
    extraction = map_extraction_result(_result_from_text(text))
    diagnosis = extraction.page1.clinical_summary.diagnosis

    assert diagnosis.value == "Viral bronchitis"
    assert diagnosis.status == "confirmed"
    assert any(
        "provisional diagnosis was also documented" in warning.lower()
        for warning in diagnosis.warnings
    )


def test_age_parser_skips_page_header_between_label_and_value():
    extraction = map_extraction_result(
        _result_from_text("Age / sex\nPage 1\n42 years / Female\n")
    )
    patient = extraction.page1.patient_details

    assert patient.age.value == "42"
    assert patient.gender.value == "Female"
    assert "Page 1" not in patient.age.evidence[0].source_text


def test_unlabeled_test_objective_text_does_not_create_diagnosis_or_medications():
    text = (
        "Page 1\n"
        "This fictional document tests diagnosis and medication extraction.\n"
        "12. Test Objectives\n"
        "The test objectives mention observations, medicine names, and dates.\n"
        "Provisional diagnosis of Fake infection.\n"
        "Medication administration record extraction includes FakeDrug 10 mg.\n"
    )
    extraction = map_extraction_result(_result_from_text(text))

    assert extraction.page1.clinical_summary.diagnosis.status == "missing"
    assert extraction.page1.clinical_summary.treatment_given == []
    assert extraction.page2.treatment_advised == []
