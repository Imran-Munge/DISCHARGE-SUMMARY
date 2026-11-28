from __future__ import annotations

from pathlib import Path
from uuid import uuid4

import pytest

from app.services.ai.contracts import EncounterContext, EvidenceSourceInfo, SourceArtifact
from app.services.ai.document_extractor import DocumentExtractorService
from app.services.ai.extraction_mapper import map_extraction_result
from app.services.ai.normalization_service import MockNormalizationService


FIXTURE_PATH = (
    Path(__file__).resolve().parents[1]
    / "local_test_data"
    / "Khan_Maaz_Fictional_Hospital_Case_Report.pdf"
)


def _exact_match_metrics(expected: set[str], predicted: set[str]) -> dict[str, float]:
    true_positives = len(expected & predicted)
    false_positives = len(predicted - expected)
    false_negatives = len(expected - predicted)
    precision = true_positives / (true_positives + false_positives) if predicted else 0.0
    recall = true_positives / (true_positives + false_negatives) if expected else 0.0
    f1 = (
        2 * precision * recall / (precision + recall)
        if precision + recall
        else 0.0
    )
    return {"precision": precision, "recall": recall, "f1": f1}


@pytest.mark.skipif(
    not FIXTURE_PATH.is_file(),
    reason="local fictional PDF fixture is not present",
)
def test_fixture_stage_metrics_and_evidence_support():
    upload_id = uuid4()
    extraction_result = DocumentExtractorService().extract(
        upload_id=upload_id,
        filename=FIXTURE_PATH.name,
        content_type="application/pdf",
        body=FIXTURE_PATH.read_bytes(),
    )
    mapped = map_extraction_result(extraction_result)
    patient = mapped.page1.patient_details
    diagnosis = mapped.page1.clinical_summary.diagnosis
    treatment_given = mapped.page1.clinical_summary.treatment_given
    treatment_advised = mapped.page2.treatment_advised

    expected_extraction_facts = {
        "age=42",
        "gender=Male",
        "patient_identifier=SIM-26-004817",
        "admission_date=03 November 2026",
        "discharge_date=07 November 2026",
        "diagnosis=uncertain:community-acquired lower respiratory tract infection",
        *(
            f"treatment_given={name}"
            for name in (
                "Paracetamol 500 mg tablet",
                "Amoxicillin-clavulanate 625 mg tablet",
                "Pantoprazole 40 mg tablet",
                "Ambroxol 30 mg tablet",
                "Normal saline 0.9% infusion",
            )
        ),
        *(
            f"treatment_advised={name}"
            for name in (
                "Amoxicillin-clavulanate 625 mg tablet",
                "paracetamol 500 mg tablet",
                "pantoprazole 40 mg tablet",
            )
        ),
    }
    predicted_extraction_facts = {
        f"age={patient.age.value}",
        f"gender={patient.gender.value}",
        f"patient_identifier={patient.uhid.value}",
        f"admission_date={patient.admission_date.value}",
        f"discharge_date={patient.discharge_date.value}",
        f"diagnosis={diagnosis.status}:{diagnosis.value}",
        *(f"treatment_given={row.medicine.value}" for row in treatment_given),
        *(f"treatment_advised={row.medicine.value}" for row in treatment_advised),
    }
    extraction_metrics = _exact_match_metrics(
        expected_extraction_facts,
        predicted_extraction_facts,
    )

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
        encounter_number="LOCAL-EVALUATION",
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
    normalized = MockNormalizationService().normalize(context).data
    expected_normalized_facts = {
        "diagnosis=uncertain:community-acquired lower respiratory tract infection",
        *(
            f"discharge_medication={name}"
            for name in (
                "Amoxicillin-clavulanate 625 mg tablet",
                "paracetamol 500 mg tablet",
                "pantoprazole 40 mg tablet",
            )
        ),
    }
    predicted_normalized_facts = {
        f"diagnosis={item.name.negation}:{item.name.selected_value}"
        for item in normalized.diagnoses
    } | {
        f"discharge_medication={item.name.selected_value}"
        for item in normalized.medications
        if item.name.selected_value
    }
    normalization_metrics = _exact_match_metrics(
        expected_normalized_facts,
        predicted_normalized_facts,
    )

    assert extraction_metrics == {"precision": 1.0, "recall": 1.0, "f1": 1.0}
    assert normalization_metrics == {"precision": 1.0, "recall": 1.0, "f1": 1.0}
    assert all(
        evidence.source_text
        in extraction_result.pages[evidence.source_page - 1].text
        for field in (
            patient.uhid,
            patient.age,
            patient.gender,
            patient.admission_date,
            patient.discharge_date,
            diagnosis,
        )
        for evidence in field.evidence
    )
    assert len(expected_extraction_facts) == 14
    assert len(expected_normalized_facts) == 4
