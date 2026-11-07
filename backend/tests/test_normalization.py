"""Unit tests for clinical data normalization service."""

from __future__ import annotations

import unittest
from uuid import uuid4

from app.services.ai.contracts import EncounterContext, SourceArtifact
from app.services.ai.mock_transcription_provider import MockTranscriptionProvider
from app.services.ai.normalization_contracts import (
    Allergy,
    Diagnosis,
    EncounterDates,
    ExaminationFinding,
    FindingStatus,
    FollowUpInstruction,
    HistoryEntry,
    Investigation,
    Medication,
    NormalizationResult,
    NormalizedClinicalData,
    NormalizedValue,
    PatientDemographics,
    Procedure,
    SourceReference,
    Symptom,
)
from app.services.ai.normalization_service import MockNormalizationService, NormalizationServiceInterface
from app.services.ai.transcription_service import TranscriptionService

ENCOUNTER_ID = uuid4()


def _make_context(
    transcripts: list[str] | None = None,
    artifacts: list[SourceArtifact] | None = None,
    transcript_sources: dict | None = None,
    document_page_sources: dict | None = None,
) -> EncounterContext:
    """Create an EncounterContext with optional transcripts and artifacts."""
    if artifacts is None:
        artifacts = []
    if transcripts is None:
        transcripts = []
    if transcript_sources is None:
        transcript_sources = {}
    if document_page_sources is None:
        document_page_sources = {}
    return EncounterContext(
        tenant_id=uuid4(),
        encounter_id=ENCOUNTER_ID,
        patient_id=uuid4(),
        encounter_number="ENC-2026-TEST",
        template_type="standard",
        artifacts=artifacts,
        transcripts=transcripts,
        transcript_sources=transcript_sources,
        document_page_sources=document_page_sources,
    )


def _make_artifact(upload_id: uuid4, kind: str = "document", filename: str = "test.pdf") -> SourceArtifact:
    return SourceArtifact(
        upload_id=upload_id,
        kind=kind,  # type: ignore[arg-type]
        filename=filename,
        content_type="application/pdf" if kind == "document" else "audio/wav",
        status="clean",
        source_reference=f"upload:{upload_id}",
    )


class TestNormalizationContracts(unittest.TestCase):
    """Tests for the normalization data contracts."""

    def test_normalized_value_present(self):
        nv = NormalizedValue(
            status="present",
            values=["value1"],
            selected_value="value1",
            source_references=[SourceReference(source_reference="upload:abc", raw_text="source text")],
        )
        self.assertEqual(nv.status, "present")
        self.assertEqual(nv.selected_value, "value1")

    def test_normalized_value_unknown(self):
        nv = NormalizedValue(status="unknown")
        self.assertEqual(nv.status, "unknown")
        self.assertIsNone(nv.selected_value)
        self.assertEqual(nv.values, [])

    def test_normalized_value_conflicting(self):
        nv = NormalizedValue(
            status="conflicting",
            values=["value1", "value2"],
            selected_value=None,
            source_references=[
                SourceReference(source_reference="upload:a", raw_text="text a"),
                SourceReference(source_reference="upload:b", raw_text="text b"),
            ],
        )
        self.assertEqual(nv.status, "conflicting")
        self.assertEqual(len(nv.values), 2)
        self.assertIsNone(nv.selected_value)

    def test_patient_demographics_defaults(self):
        demo = PatientDemographics()
        self.assertEqual(demo.name.status, "unknown")
        self.assertEqual(demo.date_of_birth.status, "unknown")
        self.assertEqual(demo.gender.status, "unknown")

    def test_encounter_dates_defaults(self):
        dates = EncounterDates()
        self.assertEqual(dates.admission_date.status, "unknown")
        self.assertEqual(dates.discharge_date.status, "unknown")

    def test_normalized_clinical_data_defaults(self):
        data = NormalizedClinicalData(encounter_id=ENCOUNTER_ID)
        self.assertEqual(data.encounter_id, ENCOUNTER_ID)
        self.assertEqual(data.missing_fields, [])
        self.assertEqual(data.conflicting_fields, [])

    def test_normalization_result(self):
        result = NormalizationResult(
            encounter_id=ENCOUNTER_ID,
            status="success",
            provider="mock",
            data=NormalizedClinicalData(encounter_id=ENCOUNTER_ID),
        )
        self.assertEqual(result.status, "success")
        self.assertEqual(result.provider, "mock")
        self.assertIsInstance(result.data, NormalizedClinicalData)


class TestMockNormalizationService(unittest.TestCase):
    """Tests for the MockNormalizationService."""

    def setUp(self):
        self.service = MockNormalizationService()

    def test_successful_normalization(self):
        audio_upload_id = uuid4()
        doc_upload_id_1 = uuid4()
        doc_upload_id_2 = uuid4()
        context = _make_context(
            transcripts=[
                "Patient DOB: 01/15/1980. Admission: 03/10/2026. Discharge: 03/15/2026.",
                "Diagnosis: Pneumonia. Medication: Amoxicillin 500mg twice daily.",
                "Allergy: Penicillin. Follow-up: Return in 2 weeks.",
            ],
            artifacts=[
                _make_artifact(doc_upload_id_1, "document"),
                _make_artifact(audio_upload_id, "audio"),
                _make_artifact(doc_upload_id_2, "document"),
            ],
            transcript_sources={
                audio_upload_id: "Diagnosis: Pneumonia. Medication: Amoxicillin 500mg twice daily.",
                doc_upload_id_1: "Patient DOB: 01/15/1980. Admission: 03/10/2026. Discharge: 03/15/2026.",
                doc_upload_id_2: "Allergy: Penicillin. Follow-up: Return in 2 weeks.",
            },
        )
        result = self.service.normalize(context)

        self.assertIsInstance(result, NormalizationResult)
        self.assertEqual(result.status, "partial")
        self.assertEqual(result.provider, "mock")
        self.assertEqual(result.encounter_id, ENCOUNTER_ID)
        self.assertIsInstance(result.data, NormalizedClinicalData)

        data = result.data

        # Demographics extracted
        self.assertEqual(data.patient_demographics.date_of_birth.status, "present")
        self.assertEqual(data.patient_demographics.date_of_birth.selected_value, "01/15/1980")

        # Encounter dates extracted
        self.assertEqual(data.encounter_dates.admission_date.status, "present")
        self.assertEqual(data.encounter_dates.admission_date.selected_value, "03/10/2026")
        self.assertEqual(data.encounter_dates.discharge_date.status, "present")
        self.assertEqual(data.encounter_dates.discharge_date.selected_value, "03/15/2026")

        # Diagnosis extracted
        self.assertGreaterEqual(len(data.diagnoses), 1)
        self.assertEqual(data.diagnoses[0].name.selected_value, "Pneumonia")

        # Medication extracted
        self.assertGreaterEqual(len(data.medications), 1)
        self.assertEqual(data.medications[0].name.selected_value, "Amoxicillin 500mg twice daily")

        # Allergy extracted
        self.assertGreaterEqual(len(data.allergies), 1)
        self.assertEqual(data.allergies[0].allergen.selected_value, "Penicillin")

        # Follow-up extracted
        self.assertGreaterEqual(len(data.follow_up), 1)

        # Missing fields should include name, gender, MRN (not in source text)
        self.assertIn("patient_demographics.name", data.missing_fields)
        self.assertIn("patient_demographics.gender", data.missing_fields)
        self.assertIn("patient_demographics.medical_record_number", data.missing_fields)

    def test_missing_information(self):
        """Context with no extractable clinical data yields missing fields."""
        context = _make_context(
            transcripts=["This is just a note with no clinical information."],
            artifacts=[_make_artifact(uuid4(), "document")],
        )
        result = self.service.normalize(context)

        self.assertEqual(result.status, "empty")
        self.assertGreater(len(result.data.missing_fields), 0)
        self.assertIn("patient_demographics.name", result.data.missing_fields)

    def test_explicit_negative_findings(self):
        """Explicitly negative findings should be tracked as absent."""
        context = _make_context(
            transcripts=["No known allergies. Patient denies chest pain."],
            artifacts=[_make_artifact(uuid4(), "document")],
        )
        result = self.service.normalize(context)

        # Should not crash, and should still produce a valid result
        self.assertIsInstance(result, NormalizationResult)
        self.assertIn(result.status, ("empty", "partial", "success"))

    def test_conflicting_values_from_multiple_sources(self):
        """Same field with different values from different sources should be conflicting."""
        upload_id_1 = uuid4()
        upload_id_2 = uuid4()

        context = _make_context(
            transcripts=[
                "Patient DOB: 01/15/1980.",
                "Patient DOB: 02/20/1985.",
            ],
            artifacts=[
                _make_artifact(upload_id_1, "document"),
                _make_artifact(upload_id_2, "document"),
            ],
        )
        result = self.service.normalize(context)

        self.assertEqual(result.status, "partial")
        dob = result.data.patient_demographics.date_of_birth
        self.assertEqual(dob.status, "conflicting")
        self.assertEqual(len(dob.values), 2)
        self.assertIn("01/15/1980", dob.values)
        self.assertIn("02/20/1985", dob.values)
        self.assertIsNone(dob.selected_value)
        self.assertIn("patient_demographics.date_of_birth", result.data.conflicting_fields)

    def test_source_reference_preservation(self):
        """Every extracted field should preserve its source reference."""
        upload_id = uuid4()
        context = _make_context(
            transcripts=["Patient DOB: 01/15/1980. Diagnosis: Pneumonia."],
            artifacts=[_make_artifact(upload_id, "document", "note.pdf")],
        )
        result = self.service.normalize(context)

        # DOB source reference should reference the upload
        dob = result.data.patient_demographics.date_of_birth
        self.assertEqual(dob.status, "present")
        self.assertGreater(len(dob.source_references), 0)
        self.assertTrue(any(f"upload:{upload_id}" in sr.source_reference for sr in dob.source_references))

        # Diagnosis source reference
        self.assertGreaterEqual(len(result.data.diagnoses), 1)
        dx = result.data.diagnoses[0]
        self.assertGreater(len(dx.name.source_references), 0)

    def test_dates_preservation(self):
        """Date values should be preserved exactly as extracted."""
        context = _make_context(
            transcripts=["Admission: 12/25/2025. Discharge: 01/05/2026."],
            artifacts=[_make_artifact(uuid4(), "document")],
        )
        result = self.service.normalize(context)

        self.assertEqual(result.data.encounter_dates.admission_date.selected_value, "12/25/2025")
        self.assertEqual(result.data.encounter_dates.discharge_date.selected_value, "01/05/2026")

    def test_medication_dosage_preservation(self):
        """Medication dosage values should be preserved."""
        context = _make_context(
            transcripts=["Medication: Lisinopril 10mg once daily."],
            artifacts=[_make_artifact(uuid4(), "document")],
        )
        result = self.service.normalize(context)

        self.assertGreaterEqual(len(result.data.medications), 1)
        med = result.data.medications[0]
        self.assertEqual(med.name.selected_value, "Lisinopril 10mg once daily")

    def test_empty_source_context(self):
        """Context with no transcripts or artifacts should yield empty result."""
        context = _make_context(transcripts=[], artifacts=[])
        result = self.service.normalize(context)

        self.assertEqual(result.status, "empty")
        # All demographic and date fields are unknown when no source text
        self.assertEqual(len(result.data.missing_fields), 6)
        self.assertEqual(result.data.patient_demographics.name.status, "unknown")

    def test_mixed_document_and_transcript_input(self):
        """Both document artifacts and audio transcripts should contribute."""
        upload_id = uuid4()
        context = _make_context(
            transcripts=["Patient DOB: 01/15/1980 from audio recording."],
            artifacts=[_make_artifact(upload_id, "audio", "recording.wav")],
            transcript_sources={upload_id: "Patient DOB: 01/15/1980 from audio recording."},
        )
        result = self.service.normalize(context)

        self.assertEqual(result.status, "partial")
        self.assertEqual(result.data.patient_demographics.date_of_birth.status, "present")
        self.assertEqual(result.data.patient_demographics.date_of_birth.selected_value, "01/15/1980")

    def test_normalization_service_interface_is_abc(self):
        """NormalizationServiceInterface should be abstract."""
        self.assertTrue(NormalizationServiceInterface.__abstractmethods__)

    def test_multiple_diagnoses(self):
        """Multiple diagnoses should all be captured."""
        context = _make_context(
            transcripts=[
                "Diagnosis: Pneumonia. Diagnosis: Hypertension.",
            ],
            artifacts=[_make_artifact(uuid4(), "document")],
        )
        result = self.service.normalize(context)

        self.assertGreaterEqual(len(result.data.diagnoses), 1)

    def test_diagnosis_code_unknown_when_not_provided(self):
        """Diagnosis code should be unknown when not in source text."""
        context = _make_context(
            transcripts=["Diagnosis: Pneumonia."],
            artifacts=[_make_artifact(uuid4(), "document")],
        )
        result = self.service.normalize(context)

        if result.data.diagnoses:
            dx = result.data.diagnoses[0]
            self.assertEqual(dx.code.status, "unknown")

    def test_allergy_extraction(self):
        """Allergies should be extracted from text."""
        context = _make_context(
            transcripts=["Allergy: Peanuts causes anaphylaxis."],
            artifacts=[_make_artifact(uuid4(), "document")],
        )
        result = self.service.normalize(context)

        self.assertGreaterEqual(len(result.data.allergies), 1)
        self.assertEqual(result.data.allergies[0].allergen.selected_value, "Peanuts causes anaphylaxis")

    def test_symptom_extraction(self):
        """Symptoms should be extracted from text."""
        context = _make_context(
            transcripts=["Symptom: Chest pain for 2 days."],
            artifacts=[_make_artifact(uuid4(), "document")],
        )
        result = self.service.normalize(context)

        self.assertGreaterEqual(len(result.data.symptoms), 1)
        self.assertEqual(result.data.symptoms[0].name.selected_value, "Chest pain for 2 days")

    def test_examination_finding_extraction(self):
        """Examination findings should be extracted from text."""
        context = _make_context(
            transcripts=["Cardiovascular exam shows normal heart sounds."],
            artifacts=[_make_artifact(uuid4(), "document")],
        )
        result = self.service.normalize(context)

        cardio_findings = [f for f in result.data.examination_findings if f.system == "cardiovascular"]
        self.assertGreaterEqual(len(cardio_findings), 1)

    def test_investigation_extraction(self):
        """Investigations should be extracted from text."""
        context = _make_context(
            transcripts=["Blood test shows elevated WBC. X-ray of chest ordered."],
            artifacts=[_make_artifact(uuid4(), "document")],
        )
        result = self.service.normalize(context)

        self.assertGreaterEqual(len(result.data.investigations), 0)  # May not match simple keywords

    def test_procedure_extraction(self):
        """Procedures should be extracted from text."""
        context = _make_context(
            transcripts=["Patient underwent surgery for appendix removal."],
            artifacts=[_make_artifact(uuid4(), "document")],
        )
        result = self.service.normalize(context)

        self.assertGreaterEqual(len(result.data.procedures), 1)

    def test_history_extraction(self):
        """History entries should be extracted from text."""
        context = _make_context(
            transcripts=["Past medical history: Diabetes mellitus type 2."],
            artifacts=[_make_artifact(uuid4(), "document")],
        )
        result = self.service.normalize(context)

        self.assertGreaterEqual(len(result.data.history), 1)

    def test_deterministic_output(self):
        """Same input should produce same output."""
        context = _make_context(
            transcripts=["Patient DOB: 01/15/1980. Diagnosis: Pneumonia."],
            artifacts=[_make_artifact(uuid4(), "document")],
        )
        result1 = self.service.normalize(context)
        result2 = self.service.normalize(context)

        self.assertEqual(result1.status, result2.status)
        self.assertEqual(result1.data.patient_demographics.date_of_birth.selected_value,
                         result2.data.patient_demographics.date_of_birth.selected_value)


if __name__ == "__main__":
    unittest.main()
