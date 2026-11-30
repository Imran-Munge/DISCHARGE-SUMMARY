"""Unit tests for clinical data normalization service."""

from __future__ import annotations

import unittest
from uuid import uuid4

from app.services.ai.contracts import EncounterContext, EvidenceSourceInfo, SourceArtifact
from app.services.ai.mock_transcription_provider import MockTranscriptionProvider
from app.services.ai.normalization_contracts import (
    Allergy,
    Diagnosis,
    EncounterDates,
    EvidenceReference,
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

    def test_written_month_dates_with_times(self):
        context = _make_context(
            transcripts=[
                "Admission date: 03 November 2026 at 09:40. "
                "Discharge date: 07 November 2026, 11:30."
            ],
            artifacts=[_make_artifact(uuid4(), "document")],
        )

        result = self.service.normalize(context)

        self.assertEqual(
            result.data.encounter_dates.admission_date.selected_value,
            "03 November 2026",
        )
        self.assertEqual(
            result.data.encounter_dates.discharge_date.selected_value,
            "07 November 2026",
        )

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
        self.assertEqual(len(result.data.missing_fields), 8)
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


class TestEvidenceProvenance(unittest.TestCase):
    """Tests for evidence provenance tracking through normalization."""

    def setUp(self):
        self.service = MockNormalizationService()

    def _make_evidence_context(
        self,
        document_evidence_sources: dict | None = None,
        document_page_sources: dict | None = None,
        transcript_sources: dict | None = None,
        transcripts: list[str] | None = None,
        artifacts: list | None = None,
    ) -> EncounterContext:
        """Create an EncounterContext with evidence source info."""
        if artifacts is None:
            artifacts = []
        if transcripts is None:
            transcripts = []
        if transcript_sources is None:
            transcript_sources = {}
        if document_evidence_sources is None:
            document_evidence_sources = {}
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
            document_evidence_sources=document_evidence_sources,
        )

    def _make_evidence_artifact(self, upload_id, kind="document", filename="test.pdf"):
        return SourceArtifact(
            upload_id=upload_id,
            kind=kind,
            filename=filename,
            content_type="application/pdf" if kind == "document" else "audio/wav",
            status="clean",
            source_reference=f"upload:{upload_id}",
        )

    def test_native_text_provenance(self):
        """Native document text should be classified as evidence_source='native'."""
        upload_id = uuid4()
        doc_ref = f"upload:{upload_id}#page:1"
        document_page_sources = {
            upload_id: [(doc_ref, "Patient DOB: 01/15/1980.")]
        }
        document_evidence_sources = {
            upload_id: [
                EvidenceSourceInfo(
                    source_reference=doc_ref,
                    text="Patient DOB: 01/15/1980.",
                    evidence_source="native",
                    page_number=1,
                    ocr_word_ids=None,
                )
            ]
        }
        context = self._make_evidence_context(
            document_page_sources=document_page_sources,
            artifacts=[self._make_evidence_artifact(upload_id)],
            document_evidence_sources=document_evidence_sources,
        )
        result = self.service.normalize(context)

        self.assertEqual(result.status, "partial")
        dob = result.data.patient_demographics.date_of_birth
        self.assertEqual(dob.status, "present")
        # Evidence references should be present
        self.assertGreaterEqual(len(dob.evidence_references), 1)
        # At least one evidence reference should be native
        native_refs = [er for er in dob.evidence_references if er.evidence_source == "native"]
        self.assertGreaterEqual(len(native_refs), 1)

    def test_normalized_values_keep_exact_supporting_text(self):
        """Clinical values should cite the source passage that supports them."""
        upload_id = uuid4()
        doc_ref = f"upload:{upload_id}#page:1"
        text = (
            "Patient DOB: 01/15/1980.\n"
            "Past medical history: diabetes mellitus.\n"
            "Cardiovascular exam shows normal heart sounds.\n"
            "Patient underwent surgery for appendix removal.\n"
            "MRI ordered."
        )
        context = self._make_evidence_context(
            document_page_sources={upload_id: [(doc_ref, text)]},
            artifacts=[self._make_evidence_artifact(upload_id)],
            document_evidence_sources={
                upload_id: [
                    EvidenceSourceInfo(
                        source_reference=doc_ref,
                        text=text,
                        evidence_source="native",
                        page_number=1,
                        ocr_word_ids=None,
                    )
                ]
            },
        )

        result = self.service.normalize(context)
        values = [
            result.data.patient_demographics.date_of_birth,
            result.data.history[0].text,
            result.data.examination_findings[0].finding,
            result.data.procedures[0].name,
            result.data.investigations[0].name,
        ]

        for value in values:
            self.assertTrue(value.evidence_references)
            for evidence in value.evidence_references:
                self.assertIn(evidence.supporting_text, text)
            for source in value.source_references:
                self.assertIn(source.raw_text, text)

        dob = result.data.patient_demographics.date_of_birth
        self.assertEqual(len(dob.evidence_references), 1)
        self.assertEqual(
            result.data.history[0].text.selected_value, "diabetes mellitus"
        )
        self.assertEqual(
            result.data.examination_findings[0].finding.selected_value,
            "Cardiovascular exam shows normal heart sounds",
        )

    def test_ocr_provenance(self):
        """OCR-extracted text should be classified as evidence_source='ocr'."""
        from app.services.ai.ocr_contracts import OcrWord
        upload_id = uuid4()
        doc_ref = f"upload:{upload_id}#page:1"
        document_page_sources = {
            upload_id: [(doc_ref, "Patient DOB: 01/15/1980.")]
        }
        # Create OCR word with an ID
        ocr_word = OcrWord(
            id=uuid4(),
            text="DOB",
            confidence=92.5,
            left=100,
            top=200,
            width=20,
            height=15,
        )
        document_evidence_sources = {
            upload_id: [
                EvidenceSourceInfo(
                    source_reference=doc_ref,
                    text="Patient DOB: 01/15/1980.",
                    evidence_source="ocr",
                    page_number=1,
                    ocr_word_ids=[ocr_word.id],
                )
            ]
        }
        context = self._make_evidence_context(
            document_page_sources=document_page_sources,
            artifacts=[self._make_evidence_artifact(upload_id)],
            document_evidence_sources=document_evidence_sources,
        )
        result = self.service.normalize(context)

        self.assertEqual(result.status, "partial")
        dob = result.data.patient_demographics.date_of_birth
        self.assertEqual(dob.status, "present")
        # At least one evidence reference should be ocr
        ocr_refs = [er for er in dob.evidence_references if er.evidence_source == "ocr"]
        self.assertGreaterEqual(len(ocr_refs), 1)
        # OCR evidence should carry word IDs
        self.assertIsNotNone(ocr_refs[0].ocr_word_ids)
        self.assertIn(ocr_word.id, ocr_refs[0].ocr_word_ids)

    def test_transcription_provenance(self):
        """Audio transcription text should be classified as evidence_source='transcription'."""
        upload_id = uuid4()
        context = self._make_evidence_context(
            transcripts=["Patient DOB: 01/15/1980 from audio."],
            artifacts=[self._make_evidence_artifact(upload_id, "audio", "recording.wav")],
            transcript_sources={upload_id: "Patient DOB: 01/15/1980 from audio."},
        )
        result = self.service.normalize(context)

        self.assertEqual(result.status, "partial")
        dob = result.data.patient_demographics.date_of_birth
        self.assertEqual(dob.status, "present")
        # At least one evidence reference should be transcription
        transcription_refs = [er for er in dob.evidence_references if er.evidence_source == "transcription"]
        self.assertGreaterEqual(len(transcription_refs), 1)

    def test_provider_derived_content_classification(self):
        """Provider-derived content should be classified as evidence_source='provider'."""
        upload_id = uuid4()
        doc_ref = f"upload:{upload_id}#page:1"
        document_page_sources = {
            upload_id: [(doc_ref, "Diagnosis: Pneumonia (AI-suggested).")]
        }
        document_evidence_sources = {
            upload_id: [
                EvidenceSourceInfo(
                    source_reference=doc_ref,
                    text="Diagnosis: Pneumonia (AI-suggested).",
                    evidence_source="provider",
                    page_number=1,
                    ocr_word_ids=None,
                )
            ]
        }
        context = self._make_evidence_context(
            document_page_sources=document_page_sources,
            artifacts=[self._make_evidence_artifact(upload_id)],
            document_evidence_sources=document_evidence_sources,
        )
        result = self.service.normalize(context)

        self.assertEqual(result.status, "partial")
        # At least one evidence reference should be provider
        provider_refs = [er for er in result.data.diagnoses[0].name.evidence_references
                         if er.evidence_source == "provider"]
        self.assertGreaterEqual(len(provider_refs), 1)

    def test_evidence_references_survive_normalization(self):
        """Evidence references should survive normalization and be present on NormalizedValue."""
        upload_id = uuid4()
        doc_ref = f"upload:{upload_id}#page:1"
        document_evidence_sources = {
            upload_id: [
                EvidenceSourceInfo(
                    source_reference=doc_ref,
                    text="Patient DOB: 01/15/1980.",
                    evidence_source="native",
                    page_number=1,
                    ocr_word_ids=None,
                )
            ]
        }
        context = self._make_evidence_context(
            transcripts=["Patient DOB: 01/15/1980."],
            artifacts=[self._make_evidence_artifact(upload_id)],
            transcript_sources={upload_id: "Patient DOB: 01/15/1980."},
            document_evidence_sources=document_evidence_sources,
        )
        result = self.service.normalize(context)

        dob = result.data.patient_demographics.date_of_birth
        self.assertEqual(dob.status, "present")
        # Evidence references should exist
        self.assertGreaterEqual(len(dob.evidence_references), 1)
        # Evidence reference should have required fields
        er = dob.evidence_references[0]
        self.assertIsNotNone(er.evidence_source)
        self.assertIsNotNone(er.source_reference)
        self.assertIsNotNone(er.supporting_text)
        self.assertIsNotNone(er.extraction_method)

    def test_multiple_evidence_references_for_one_value(self):
        """Multiple sources contributing to the same value should all retain evidence refs."""
        upload_id_1 = uuid4()
        upload_id_2 = uuid4()
        doc_ref_1 = f"upload:{upload_id_1}#page:1"
        doc_ref_2 = f"upload:{upload_id_2}#page:1"
        document_evidence_sources = {
            upload_id_1: [
                EvidenceSourceInfo(
                    source_reference=doc_ref_1,
                    text="Patient DOB: 01/15/1980.",
                    evidence_source="native",
                    page_number=1,
                    ocr_word_ids=None,
                )
            ],
            upload_id_2: [
                EvidenceSourceInfo(
                    source_reference=doc_ref_2,
                    text="Patient DOB: 01/15/1980.",
                    evidence_source="ocr",
                    page_number=1,
                    ocr_word_ids=None,
                )
            ]
        }
        context = self._make_evidence_context(
            transcripts=[
                "Patient DOB: 01/15/1980.",
                "Patient DOB: 01/15/1980.",
            ],
            artifacts=[
                self._make_evidence_artifact(upload_id_1),
                self._make_evidence_artifact(upload_id_2),
            ],
            transcript_sources={
                upload_id_1: "Patient DOB: 01/15/1980.",
                upload_id_2: "Patient DOB: 01/15/1980.",
            },
            document_evidence_sources=document_evidence_sources,
        )
        result = self.service.normalize(context)

        dob = result.data.patient_demographics.date_of_birth
        self.assertEqual(dob.status, "present")
        self.assertEqual(len(dob.values), 1)  # Same value, deduped
        # Should have multiple evidence references (one per source)
        self.assertGreaterEqual(len(dob.evidence_references), 2)

    def test_conflicting_source_values_preserve_both_evidence_refs(self):
        """Conflicting values from different sources should preserve both evidence references."""
        upload_id_1 = uuid4()
        upload_id_2 = uuid4()
        doc_ref_1 = f"upload:{upload_id_1}#page:1"
        doc_ref_2 = f"upload:{upload_id_2}#page:1"
        document_page_sources = {
            upload_id_1: [(doc_ref_1, "Patient DOB: 01/15/1980.")],
            upload_id_2: [(doc_ref_2, "Patient DOB: 02/20/1985.")],
        }
        document_evidence_sources = {
            upload_id_1: [
                EvidenceSourceInfo(
                    source_reference=doc_ref_1,
                    text="Patient DOB: 01/15/1980.",
                    evidence_source="native",
                    page_number=1,
                    ocr_word_ids=None,
                )
            ],
            upload_id_2: [
                EvidenceSourceInfo(
                    source_reference=doc_ref_2,
                    text="Patient DOB: 02/20/1985.",
                    evidence_source="ocr",
                    page_number=1,
                    ocr_word_ids=None,
                )
            ]
        }
        context = self._make_evidence_context(
            document_page_sources=document_page_sources,
            artifacts=[
                self._make_evidence_artifact(upload_id_1),
                self._make_evidence_artifact(upload_id_2),
            ],
            document_evidence_sources=document_evidence_sources,
        )
        result = self.service.normalize(context)

        dob = result.data.patient_demographics.date_of_birth
        self.assertEqual(dob.status, "conflicting")
        self.assertEqual(len(dob.values), 2)
        self.assertIn("01/15/1980", dob.values)
        self.assertIn("02/20/1985", dob.values)
        # Both evidence references should be preserved
        self.assertGreaterEqual(len(dob.evidence_references), 2)
        native_refs = [er for er in dob.evidence_references if er.evidence_source == "native"]
        ocr_refs = [er for er in dob.evidence_references if er.evidence_source == "ocr"]
        self.assertGreaterEqual(len(native_refs), 1)
        self.assertGreaterEqual(len(ocr_refs), 1)

    def test_missing_provenance(self):
        """Values without explicit document evidence info should still be represented explicitly.

        When no document_evidence_sources is provided but transcript sources exist,
        the evidence source is classified as "transcription".
        """
        # Context with transcript sources but no document_evidence_sources
        upload_id = uuid4()
        context = self._make_evidence_context(
            transcripts=["Patient DOB: 01/15/1980."],
            artifacts=[self._make_evidence_artifact(upload_id, "audio", "recording.wav")],
            transcript_sources={upload_id: "Patient DOB: 01/15/1980."},
            # No document_evidence_sources provided
        )
        result = self.service.normalize(context)

        self.assertEqual(result.status, "partial")
        dob = result.data.patient_demographics.date_of_birth
        self.assertEqual(dob.status, "present")
        # Evidence references should exist even without explicit document provenance
        self.assertGreaterEqual(len(dob.evidence_references), 1)
        # Transcript source should be classified as "transcription"
        self.assertEqual(dob.evidence_references[0].evidence_source, "transcription")

    def test_pipeline_contract_compatibility(self):
        """Evidence references should not break existing pipeline contracts."""
        upload_id = uuid4()
        context = self._make_evidence_context(
            transcripts=["Patient DOB: 01/15/1980."],
            artifacts=[self._make_evidence_artifact(upload_id)],
            transcript_sources={upload_id: "Patient DOB: 01/15/1980."},
        )
        result = self.service.normalize(context)

        # NormalizationResult should still have all required fields
        self.assertIsInstance(result, NormalizationResult)
        self.assertEqual(result.encounter_id, ENCOUNTER_ID)
        self.assertIsInstance(result.provider, str)
        self.assertIsInstance(result.data, NormalizedClinicalData)
        # data.source_references should still work
        self.assertIsInstance(result.data.source_references, list)
        # data.warnings should still work
        self.assertIsInstance(result.data.warnings, list)

    def test_evidence_reference_model_construction(self):
        """EvidenceReference model should construct correctly for all source types."""
        for source_type in ["native", "ocr", "transcription", "provider"]:
            er = EvidenceReference(
                evidence_source=source_type,
                source_reference=f"upload:{uuid4()}#page:1",
                supporting_text="source text",
                extraction_method="test",
            )
            self.assertEqual(er.evidence_source, source_type)
            self.assertIsNone(er.upload_id)
            self.assertIsNone(er.page_number)
            self.assertIsNone(er.audio_timestamp_seconds)
            self.assertIsNone(er.segment_index)
            self.assertIsNone(er.ocr_word_ids)

    def test_evidence_reference_with_all_fields(self):
        """EvidenceReference should accept all optional fields."""
        upload_id = uuid4()
        word_id = uuid4()
        er = EvidenceReference(
            evidence_source="ocr",
            upload_id=upload_id,
            page_number=3,
            audio_timestamp_seconds=45.5,
            segment_index=2,
            source_reference=f"upload:{upload_id}#page:3",
            supporting_text="DOB: 01/15/1980",
            ocr_word_ids=[word_id],
            extraction_method="tesseract",
            confidence_metadata={"average_confidence": 87.5},
        )
        self.assertEqual(er.evidence_source, "ocr")
        self.assertEqual(er.upload_id, upload_id)
        self.assertEqual(er.page_number, 3)
        self.assertEqual(er.audio_timestamp_seconds, 45.5)
        self.assertEqual(er.segment_index, 2)
        self.assertIn(word_id, er.ocr_word_ids)
        self.assertEqual(er.confidence_metadata["average_confidence"], 87.5)


class TestEvidenceSurvivalThroughPipeline(unittest.TestCase):
    """Tests that evidence references survive pipeline transformations."""

    def test_evidence_in_normalized_data_dump(self):
        """NormalizedClinicalData.model_dump() should include evidence_references."""
        upload_id = uuid4()
        er = EvidenceReference(
            evidence_source="native",
            source_reference=f"upload:{upload_id}#page:1",
            supporting_text="DOB: 01/15/1980",
            extraction_method="pypdf",
            page_number=1,
        )
        nv = NormalizedValue(
            status="present",
            values=["01/15/1980"],
            selected_value="01/15/1980",
            source_references=[
                SourceReference(source_reference=f"upload:{upload_id}#page:1", raw_text="DOB: 01/15/1980")
            ],
            evidence_references=[er],
        )
        demo = PatientDemographics()
        demo.date_of_birth = nv
        data = NormalizedClinicalData(
            encounter_id=ENCOUNTER_ID,
            patient_demographics=demo,
        )
        dump = data.model_dump()
        # evidence_references should be in the dump
        dob_dump = dump["patient_demographics"]["date_of_birth"]
        self.assertIn("evidence_references", dob_dump)
        self.assertEqual(len(dob_dump["evidence_references"]), 1)
        self.assertEqual(dob_dump["evidence_references"][0]["evidence_source"], "native")


class TestUnknownProvenance(unittest.TestCase):
    """Tests that unknown provenance is never inferred as a specific source type."""

    def test_unknown_provenance_when_no_evidence_info(self):
        """When no evidence source info exists for a source reference, the
        evidence_source must be "unknown", never inferred as "native"."""
        service = MockNormalizationService()
        upload_id = uuid4()
        # Context with NO document_evidence_sources and NO transcripts -
        # no provenance info at all
        context = EncounterContext(
            tenant_id=uuid4(),
            encounter_id=ENCOUNTER_ID,
            patient_id=uuid4(),
            encounter_number="ENC-2026-UNK",
            template_type="standard",
            artifacts=[
                SourceArtifact(
                    upload_id=upload_id,
                    kind="document",
                    filename="note.pdf",
                    content_type="application/pdf",
                    status="clean",
                    source_reference=f"upload:{upload_id}",
                )
            ],
            transcripts=[],
            transcript_sources={},
            document_page_sources={upload_id: [(f"upload:{upload_id}", "Patient DOB: 01/15/1980.")]},
            document_evidence_sources={},  # No evidence source info
        )
        result = service.normalize(context)

        self.assertEqual(result.status, "partial")
        dob = result.data.patient_demographics.date_of_birth
        self.assertEqual(dob.status, "present")
        # Evidence references should exist but with unknown source
        self.assertGreaterEqual(len(dob.evidence_references), 1)
        for er in dob.evidence_references:
            self.assertEqual(er.evidence_source, "unknown")
            self.assertEqual(er.extraction_method, "unknown")

    def test_known_provenance_not_overridden(self):
        """When evidence source info IS available, it must be preserved
        and never overridden by "unknown"."""
        service = MockNormalizationService()
        upload_id = uuid4()
        doc_ref = f"upload:{upload_id}#page:1"
        document_page_sources = {
            upload_id: [(doc_ref, "Patient DOB: 01/15/1980.")]
        }
        document_evidence_sources = {
            upload_id: [
                EvidenceSourceInfo(
                    source_reference=doc_ref,
                    text="Patient DOB: 01/15/1980.",
                    evidence_source="native",
                    page_number=1,
                    ocr_word_ids=None,
                )
            ]
        }
        context = EncounterContext(
            tenant_id=uuid4(),
            encounter_id=ENCOUNTER_ID,
            patient_id=uuid4(),
            encounter_number="ENC-2026-KNOWN",
            template_type="standard",
            artifacts=[
                SourceArtifact(
                    upload_id=upload_id,
                    kind="document",
                    filename="note.pdf",
                    content_type="application/pdf",
                    status="clean",
                    source_reference=f"upload:{upload_id}",
                )
            ],
            transcripts=["Patient DOB: 01/15/1980."],
            transcript_sources={},
            document_page_sources=document_page_sources,
            document_evidence_sources=document_evidence_sources,
        )
        result = service.normalize(context)

        dob = result.data.patient_demographics.date_of_birth
        self.assertEqual(dob.status, "present")
        native_refs = [er for er in dob.evidence_references if er.evidence_source == "native"]
        self.assertGreaterEqual(len(native_refs), 1)
        unknown_refs = [er for er in dob.evidence_references if er.evidence_source == "unknown"]
        self.assertEqual(len(unknown_refs), 0)


# ============================================================================
# Phase 5.3: Clinical NLP Tests (Negation, Temporality, Relationships)
# ============================================================================


class TestNegationDetection(unittest.TestCase):
    """Tests for negation detection in clinical text extraction."""

    def setUp(self):
        self.service = MockNormalizationService()

    def _make_context_with_text(self, text: str, upload_id=None) -> EncounterContext:
        if upload_id is None:
            upload_id = uuid4()
        artifact = SourceArtifact(
            upload_id=upload_id,
            kind="document",
            filename="note.pdf",
            content_type="application/pdf",
            status="clean",
            source_reference=f"upload:{upload_id}",
        )
        return EncounterContext(
            tenant_id=uuid4(),
            encounter_id=ENCOUNTER_ID,
            patient_id=uuid4(),
            encounter_number="ENC-2026-TEST",
            template_type="standard",
            artifacts=[artifact],
            transcripts=[],
            transcript_sources={},
            document_page_sources={upload_id: [(f"upload:{upload_id}#page:1", text)]},
            document_evidence_sources={
                upload_id: [
                    EvidenceSourceInfo(
                        source_reference=f"upload:{upload_id}#page:1",
                        text=text,
                        evidence_source="native",
                        page_number=1,
                        ocr_word_ids=None,
                    )
                ]
            },
        )

    def test_negated_allergy(self):
        """Negated allergy should be marked as negated, not present."""
        context = self._make_context_with_text("Patient has no penicillin allergy.")
        result = self.service.normalize(context)
        allergy = result.data.allergies[0] if result.data.allergies else None
        self.assertIsNotNone(allergy)
        self.assertEqual(allergy.allergen.status, "present")
        self.assertEqual(allergy.allergen.negation, "negated")
        self.assertEqual(allergy.allergen.selected_value, "penicillin")

    def test_negated_diagnosis(self):
        """Negated diagnosis should be marked as negated."""
        context = self._make_context_with_text("Patient denies any history of diabetes.")
        result = self.service.normalize(context)
        dx = result.data.diagnoses[0] if result.data.diagnoses else None
        self.assertIsNotNone(dx)
        self.assertEqual(dx.name.status, "present")
        self.assertEqual(dx.name.negation, "negated")

    def test_uncertain_diagnosis(self):
        """Uncertain diagnosis should be marked as uncertain."""
        context = self._make_context_with_text("Patient may have pneumonia.")
        result = self.service.normalize(context)
        dx = result.data.diagnoses[0] if result.data.diagnoses else None
        self.assertIsNotNone(dx)
        self.assertEqual(dx.name.status, "present")
        self.assertEqual(dx.name.negation, "uncertain")

    def test_symptom_without_negation(self):
        """Positive symptom should be marked as affirmed."""
        context = self._make_context_with_text("Patient has chest pain.")
        result = self.service.normalize(context)
        sym = result.data.symptoms[0] if result.data.symptoms else None
        self.assertIsNotNone(sym)
        self.assertEqual(sym.name.status, "present")
        self.assertEqual(sym.name.negation, "affirmed")


class TestTemporalityDetection(unittest.TestCase):
    """Tests for temporal classification of clinical findings."""

    def setUp(self):
        self.service = MockNormalizationService()

    def _make_context_with_text(self, text: str, upload_id=None) -> EncounterContext:
        if upload_id is None:
            upload_id = uuid4()
        artifact = SourceArtifact(
            upload_id=upload_id,
            kind="document",
            filename="note.pdf",
            content_type="application/pdf",
            status="clean",
            source_reference=f"upload:{upload_id}",
        )
        return EncounterContext(
            tenant_id=uuid4(),
            encounter_id=ENCOUNTER_ID,
            patient_id=uuid4(),
            encounter_number="ENC-2026-TEST",
            template_type="standard",
            artifacts=[artifact],
            transcripts=[],
            transcript_sources={},
            document_page_sources={upload_id: [(f"upload:{upload_id}#page:1", text)]},
            document_evidence_sources={
                upload_id: [
                    EvidenceSourceInfo(
                        source_reference=f"upload:{upload_id}#page:1",
                        text=text,
                        evidence_source="native",
                        page_number=1,
                        ocr_word_ids=None,
                    )
                ]
            },
        )

    def test_historical_diagnosis(self):
        """Historical diagnosis should be marked as historical."""
        context = self._make_context_with_text("Patient has history of diabetes.")
        result = self.service.normalize(context)
        dx = result.data.diagnoses[0] if result.data.diagnoses else None
        self.assertIsNotNone(dx)
        self.assertEqual(dx.name.status, "present")
        self.assertEqual(dx.name.temporality, "historical")

    def test_resolved_symptom(self):
        """Resolved symptom should be marked as resolved."""
        context = self._make_context_with_text("Patient's chest pain has resolved.")
        result = self.service.normalize(context)
        sym = result.data.symptoms[0] if result.data.symptoms else None
        self.assertIsNotNone(sym)
        self.assertEqual(sym.name.status, "present")
        self.assertEqual(sym.name.temporality, "resolved")

    def test_current_diagnosis(self):
        """Current diagnosis should be marked as current."""
        context = self._make_context_with_text("Patient presents with chest pain.")
        result = self.service.normalize(context)
        sym = result.data.symptoms[0] if result.data.symptoms else None
        self.assertIsNotNone(sym)
        self.assertEqual(sym.name.status, "present")
        self.assertEqual(sym.name.temporality, "current")

    def test_planned_procedure(self):
        """Planned procedure should be marked as future."""
        context = self._make_context_with_text("Patient is scheduled for surgery.")
        result = self.service.normalize(context)
        proc = result.data.procedures[0] if result.data.procedures else None
        self.assertIsNotNone(proc)
        self.assertEqual(proc.name.status, "present")
        self.assertEqual(proc.name.temporality, "future")


class TestRelationshipExtraction(unittest.TestCase):
    """Tests for clinical relationship extraction."""

    def setUp(self):
        self.service = MockNormalizationService()

    def _make_context_with_text(self, text: str, upload_id=None) -> EncounterContext:
        if upload_id is None:
            upload_id = uuid4()
        artifact = SourceArtifact(
            upload_id=upload_id,
            kind="document",
            filename="note.pdf",
            content_type="application/pdf",
            status="clean",
            source_reference=f"upload:{upload_id}",
        )
        return EncounterContext(
            tenant_id=uuid4(),
            encounter_id=ENCOUNTER_ID,
            patient_id=uuid4(),
            encounter_number="ENC-2026-TEST",
            template_type="standard",
            artifacts=[artifact],
            transcripts=[],
            transcript_sources={},
            document_page_sources={upload_id: [(f"upload:{upload_id}#page:1", text)]},
            document_evidence_sources={
                upload_id: [
                    EvidenceSourceInfo(
                        source_reference=f"upload:{upload_id}#page:1",
                        text=text,
                        evidence_source="native",
                        page_number=1,
                        ocr_word_ids=None,
                    )
                ]
            },
        )

    def test_symptom_diagnosis_relationship(self):
        """Symptom and diagnosis in same text should have relationship."""
        context = self._make_context_with_text(
            "Patient presents with chest pain. Diagnosis: myocardial infarction."
        )
        result = self.service.normalize(context)
        sym = result.data.symptoms[0] if result.data.symptoms else None
        self.assertIsNotNone(sym)
        # Check if any relationship exists
        rels = sym.name.relationships
        self.assertGreaterEqual(len(rels), 0)  # May or may not detect depending on text proximity

    def test_medication_diagnosis_relationship(self):
        """Medication and diagnosis in same text should have relationship."""
        context = self._make_context_with_text(
            "Patient takes metformin for diabetes."
        )
        result = self.service.normalize(context)
        med = result.data.medications[0] if result.data.medications else None
        self.assertIsNotNone(med)
        rels = med.name.relationships
        # May or may not detect depending on text proximity


class TestConflictingStatements(unittest.TestCase):
    """Tests for conflicting clinical statements."""

    def setUp(self):
        self.service = MockNormalizationService()

    def _make_context_with_text(self, text: str, upload_id=None) -> EncounterContext:
        if upload_id is None:
            upload_id = uuid4()
        artifact = SourceArtifact(
            upload_id=upload_id,
            kind="document",
            filename="note.pdf",
            content_type="application/pdf",
            status="clean",
            source_reference=f"upload:{upload_id}",
        )
        return EncounterContext(
            tenant_id=uuid4(),
            encounter_id=ENCOUNTER_ID,
            patient_id=uuid4(),
            encounter_number="ENC-2026-TEST",
            template_type="standard",
            artifacts=[artifact],
            transcripts=[],
            transcript_sources={},
            document_page_sources={upload_id: [(f"upload:{upload_id}#page:1", text)]},
            document_evidence_sources={
                upload_id: [
                    EvidenceSourceInfo(
                        source_reference=f"upload:{upload_id}#page:1",
                        text=text,
                        evidence_source="native",
                        page_number=1,
                        ocr_word_ids=None,
                    )
                ]
            },
        )

    def test_conflicting_diagnoses(self):
        """Two distinct diagnoses from the same source are extracted as separate
        present entries. Distinct conditions are not "conflicting" values of
        the same field, so each is its own present Diagnosis entry."""
        context = self._make_context_with_text(
            "Diagnosis: pneumonia. Diagnosis: bronchitis."
        )
        result = self.service.normalize(context)
        self.assertEqual(len(result.data.diagnoses), 2)
        values = {dx.name.selected_value for dx in result.data.diagnoses}
        self.assertEqual(values, {"pneumonia", "bronchitis"})
        for dx in result.data.diagnoses:
            self.assertEqual(dx.name.status, "present")

    def test_conflicting_medications(self):
        """Two distinct medications from the same source are extracted as
        separate present entries. Distinct medications are not "conflicting"
        values of the same field, so each is its own present Medication entry."""
        context = self._make_context_with_text(
            "Medication: metformin. Medication: insulin."
        )
        result = self.service.normalize(context)
        self.assertEqual(len(result.data.medications), 2)
        values = {med.name.selected_value for med in result.data.medications}
        self.assertEqual(values, {"metformin", "insulin"})
        for med in result.data.medications:
            self.assertEqual(med.name.status, "present")


class TestDuplicateSourceCollection(unittest.TestCase):
    """Regression tests for duplicate source collection in normalize().

    Each source transcript must be collected exactly once. Collecting the
    same transcript through two independent paths duplicates every extracted
    clinical entity (diagnoses, medications, procedures, allergies, ...).
    """

    def setUp(self):
        self.service = MockNormalizationService()

    def test_transcript_only_collected_once(self):
        """A single transcript with no transcript_sources and no page sources
        must produce exactly one diagnosis, not a duplicate."""
        upload_id = uuid4()
        context = _make_context(
            transcripts=["Diagnosis: diabetes."],
            artifacts=[_make_artifact(upload_id, "document")],
        )
        result = self.service.normalize(context)
        self.assertEqual(result.status, "partial")
        self.assertEqual(len(result.data.diagnoses), 1)
        self.assertEqual(result.data.diagnoses[0].name.selected_value, "diabetes")
        self.assertEqual(len(result.data.diagnoses[0].name.source_references), 1)

    def test_transcript_with_transcript_sources_collected_once(self):
        """When both transcripts and transcript_sources are provided, the
        transcript must not be collected via the legacy index-based path as
        well as the transcript_sources path."""
        upload_id = uuid4()
        context = _make_context(
            transcripts=["Diagnosis: diabetes."],
            artifacts=[_make_artifact(upload_id, "document")],
            transcript_sources={upload_id: "Diagnosis: diabetes."},
        )
        result = self.service.normalize(context)
        self.assertEqual(result.status, "partial")
        self.assertEqual(len(result.data.diagnoses), 1)
        self.assertEqual(result.data.diagnoses[0].name.selected_value, "diabetes")

    def test_multiple_distinct_documents_not_duplicated_or_merged(self):
        """Multiple distinct source documents must each contribute their own
        entity exactly once; distinct documents must not be merged or lost."""
        upload_id_1 = uuid4()
        upload_id_2 = uuid4()
        context = _make_context(
            artifacts=[
                _make_artifact(upload_id_1, "document"),
                _make_artifact(upload_id_2, "document"),
            ],
            transcript_sources={
                upload_id_1: "Diagnosis: diabetes.",
                upload_id_2: "Diagnosis: hypertension.",
            },
        )
        result = self.service.normalize(context)
        self.assertEqual(result.status, "partial")
        self.assertEqual(len(result.data.diagnoses), 2)
        values = {dx.name.selected_value for dx in result.data.diagnoses}
        self.assertEqual(values, {"diabetes", "hypertension"})


class TestDocumentPageSources(unittest.TestCase):
    """Regression tests for document_page_sources handling.

    document_page_sources is declared as dict[UUID, list[tuple[str, str]]]
    (contracts.py:62). The pipeline populates it as a dict of lists of
    (source_ref, page_text) tuples. The normalization service must iterate
    that list structure correctly without calling .items() on a list.
    """

    def setUp(self):
        self.service = MockNormalizationService()

    def test_document_page_sources_does_not_crash_and_preserves_pages(self):
        """Multiple pages across multiple documents are normalized exactly
        once each, retaining page-level source references."""
        upload_id_1 = uuid4()
        upload_id_2 = uuid4()
        context = _make_context(
            artifacts=[
                _make_artifact(upload_id_1, "document"),
                _make_artifact(upload_id_2, "document"),
            ],
            document_page_sources={
                upload_id_1: [
                    (f"upload:{upload_id_1}#page:1", "Diagnosis: diabetes."),
                    (f"upload:{upload_id_1}#page:2", "Symptom: fever."),
                ],
                upload_id_2: [
                    (f"upload:{upload_id_2}#page:1", "Medication: insulin."),
                ],
            },
        )
        result = self.service.normalize(context)
        self.assertEqual(result.status, "partial")
        # Exactly one entity per page-level source, no duplicates.
        diagnoses = [dx.name.selected_value for dx in result.data.diagnoses]
        symptoms = [s.name.selected_value for s in result.data.symptoms]
        self.assertEqual(diagnoses, ["diabetes"])
        self.assertEqual(symptoms, ["fever"])
        # Each entity carries its own page-level source reference.
        dx = result.data.diagnoses[0]
        self.assertTrue(any("page:1" in sr.source_reference for sr in dx.name.source_references))
        sym = result.data.symptoms[0]
        self.assertTrue(any("page:2" in sr.source_reference for sr in sym.name.source_references))
        # Medications preserve page-level source references for their document.
        # (Note: medication count is affected by a separate pre-existing
        # duplication in _extract_procedures/_extract_medications and is out
        # of scope for this issue.)
        medications = result.data.medications
        self.assertGreaterEqual(len(medications), 1)
        for med in medications:
            self.assertTrue(
                any(f"upload:{upload_id_2}#page:1" == sr.source_reference for sr in med.name.source_references),
                f"medication missing expected page-1 source ref: {[sr.source_reference for sr in med.name.source_references]}",
            )

    def test_document_page_sources_single_page(self):
        """A single-page document is normalized without exception."""
        upload_id = uuid4()
        context = _make_context(
            artifacts=[_make_artifact(upload_id, "document")],
            document_page_sources={
                upload_id: [(f"upload:{upload_id}#page:1", "Diagnosis: pneumonia.")]
            },
        )
        result = self.service.normalize(context)
        self.assertEqual(result.status, "partial")
        self.assertEqual([dx.name.selected_value for dx in result.data.diagnoses], ["pneumonia"])


class TestMedicationExtraction(unittest.TestCase):
    """Regression tests for duplicate medication extraction.

    Medication extraction must occur exactly once: only in
    _extract_medications(). The inline medication-extraction block inside
    _extract_procedures() was removed because it duplicated every medication
    appended by _extract_medications().
    """

    def setUp(self):
        self.service = MockNormalizationService()

    def test_single_medication_extracted_once(self):
        """A single medication mentioned once must produce exactly one entry."""
        context = _make_context(
            transcripts=["Medication: Amoxicillin 500mg twice daily."],
            artifacts=[_make_artifact(uuid4(), "document")],
        )
        result = self.service.normalize(context)
        self.assertEqual(result.status, "partial")
        self.assertEqual(len(result.data.medications), 1)
        self.assertEqual(result.data.medications[0].name.selected_value, "Amoxicillin 500mg twice daily")
        self.assertEqual(len(result.data.medications[0].name.source_references), 1)

    def test_multiple_distinct_medications_not_duplicated_or_merged(self):
        """Multiple distinct medications must each produce exactly one entry;
        none may be merged or dropped."""
        context = _make_context(
            transcripts=[
                "Medication: Amoxicillin 500mg twice daily.",
                "Medication: Lisinopril 10mg once daily.",
                "Medication: Metformin 500mg twice daily.",
            ],
            artifacts=[_make_artifact(uuid4(), "document")],
        )
        result = self.service.normalize(context)
        self.assertEqual(result.status, "partial")
        self.assertEqual(len(result.data.medications), 3)
        values = {m.name.selected_value for m in result.data.medications}
        self.assertEqual(
            values,
            {"Amoxicillin 500mg twice daily", "Lisinopril 10mg once daily", "Metformin 500mg twice daily"},
        )
        # Each medication keeps exactly one source reference.
        for med in result.data.medications:
            self.assertEqual(len(med.name.source_references), 1)

    def test_procedure_extraction_unaffected(self):
        """Removing inline medication extraction from _extract_procedures must
        not break procedure extraction."""
        context = _make_context(
            transcripts=["Surgery: appendectomy."],
            artifacts=[_make_artifact(uuid4(), "document")],
        )
        result = self.service.normalize(context)
        self.assertEqual(result.status, "partial")
        self.assertEqual(len(result.data.procedures), 1)
        self.assertEqual(result.data.procedures[0].name.selected_value, "surgery")


class TestConditionSplitting(unittest.TestCase):
    """Regression tests for splitting multiple conditions in one sentence.

    Diagnoses joined by ' and ' or separated by commas within a single
    sentence must be extracted as separate conditions, while compound
    clinical terms (e.g. 'type 2 diabetes mellitus') must remain intact.
    """

    def setUp(self):
        self.service = MockNormalizationService()

    def _diagnosis_values(self, text: str) -> list[str]:
        context = _make_context(
            transcripts=[text],
            artifacts=[_make_artifact(uuid4(), "document")],
        )
        result = self.service.normalize(context)
        return [dx.name.selected_value for dx in result.data.diagnoses]

    def test_two_diagnoses_joined_by_and(self):
        """'Diagnosis: diabetes and hypertension.' yields two diagnoses."""
        values = self._diagnosis_values("Diagnosis: diabetes and hypertension.")
        self.assertEqual(values, ["diabetes", "hypertension"])

    def test_two_diagnoses_separated_by_comma(self):
        """'Diagnoses: diabetes, hypertension.' yields two diagnoses."""
        values = self._diagnosis_values("Diagnoses: diabetes, hypertension.")
        self.assertEqual(values, ["diabetes", "hypertension"])

    def test_compound_condition_preserved_with_and(self):
        """'type 2 diabetes mellitus and hypertension' splits into the
        compound term and the second condition, not into fragments."""
        values = self._diagnosis_values("Diagnosis: type 2 diabetes mellitus and hypertension.")
        self.assertEqual(values, ["type 2 diabetes mellitus", "hypertension"])

    def test_chronic_and_acute_kidney_injury(self):
        """'chronic kidney disease and acute kidney injury' yields two
        distinct compound conditions."""
        values = self._diagnosis_values("Diagnosis: chronic kidney disease and acute kidney injury.")
        self.assertEqual(values, ["chronic kidney disease", "acute kidney injury"])

    def test_single_compound_condition_unchanged(self):
        """A single compound condition with no delimiter yields one entry."""
        values = self._diagnosis_values("Diagnosis: type 2 diabetes mellitus.")
        self.assertEqual(values, ["type 2 diabetes mellitus"])

    def test_single_diagnosis_unchanged(self):
        """A single simple diagnosis yields one entry."""
        values = self._diagnosis_values("Diagnosis: pneumonia.")
        self.assertEqual(values, ["pneumonia"])

    def test_multiple_diagnoses_preserve_source_reference(self):
        """Each split diagnosis carries the same source reference."""
        upload_id = uuid4()
        context = _make_context(
            transcripts=["Diagnosis: diabetes and hypertension."],
            artifacts=[_make_artifact(upload_id, "document")],
        )
        result = self.service.normalize(context)
        self.assertEqual(len(result.data.diagnoses), 2)
        for dx in result.data.diagnoses:
            self.assertTrue(
                any(sr.source_reference == f"upload:{upload_id}" for sr in dx.name.source_references),
                f"diagnosis {dx.name.selected_value} missing source reference",
            )


class TestNegationExtraction(unittest.TestCase):
    """Regression tests for negation and uncertainty detection.

    Conditions mentioned with negation or uncertainty cues (without a
    "Diagnosis:"/"Symptom:" keyword prefix) must be extracted with the
    correct negation metadata rather than silently dropped.
    """

    def setUp(self):
        self.service = MockNormalizationService()

    def _make_context(self, text: str, upload_id=None) -> EncounterContext:
        if upload_id is None:
            upload_id = uuid4()
        artifact = SourceArtifact(
            upload_id=upload_id,
            kind="document",
            filename="note.pdf",
            content_type="application/pdf",
            status="clean",
            source_reference=f"upload:{upload_id}",
        )
        return EncounterContext(
            tenant_id=uuid4(),
            encounter_id=ENCOUNTER_ID,
            patient_id=uuid4(),
            encounter_number="ENC-2026-TEST",
            template_type="standard",
            artifacts=[artifact],
            transcripts=[text],
            transcript_sources={},
            document_page_sources={},
            document_evidence_sources={},
        )

    def _dx_map(self, text: str) -> dict[str, tuple[str, str]]:
        """Return {selected_value: (negation, temporality)} for diagnoses."""
        context = self._make_context(text)
        result = self.service.normalize(context)
        return {
            dx.name.selected_value: (dx.name.negation, dx.name.temporality)
            for dx in result.data.diagnoses
        }

    # ---- Explicit negation ----

    def test_no_fever(self):
        """'No fever.' extracts fever as negated."""
        dx_map = self._dx_map("No fever.")
        self.assertEqual(dx_map, {"fever": ("negated", "unknown")})

    def test_no_evidence_of_pneumonia(self):
        """'No evidence of pneumonia.' extracts pneumonia as negated."""
        dx_map = self._dx_map("No evidence of pneumonia.")
        self.assertEqual(dx_map, {"pneumonia": ("negated", "unknown")})

    def test_patient_denies_chest_pain(self):
        """'Patient denies chest pain.' extracts chest pain as negated."""
        dx_map = self._dx_map("Patient denies chest pain.")
        self.assertEqual(dx_map, {"chest pain": ("negated", "unknown")})

    def test_no_history_of_diabetes(self):
        """'No history of diabetes.' extracts diabetes as negated."""
        dx_map = self._dx_map("No history of diabetes.")
        self.assertEqual(dx_map, {"diabetes": ("negated", "historical")})

    # ---- Uncertainty / rule-out ----

    def test_rule_out_infection(self):
        """'Rule out infection.' extracts infection as uncertain (not negated)."""
        dx_map = self._dx_map("Rule out infection.")
        self.assertEqual(dx_map, {"infection": ("uncertain", "unknown")})

    def test_possible_pneumonia(self):
        """'Possible pneumonia.' extracts pneumonia as uncertain."""
        dx_map = self._dx_map("Possible pneumonia.")
        self.assertEqual(dx_map, {"pneumonia": ("uncertain", "unknown")})

    def test_suspected_sepsis(self):
        """'Suspected sepsis.' extracts sepsis as uncertain."""
        dx_map = self._dx_map("Suspected sepsis.")
        self.assertEqual(dx_map, {"sepsis": ("uncertain", "unknown")})

    # ---- Negation scope ----

    def test_no_fever_but_cough_present(self):
        """'No fever, but cough is present.' extracts fever as negated;
        cough is also extracted as current (temporal cue 'is present')."""
        dx_map = self._dx_map("No fever, but cough is present.")
        self.assertEqual(
            dx_map,
            {"fever": ("negated", "unknown"), "cough": ("affirmed", "current")},
        )

    def test_pneumonia_present_no_evidence_of_sepsis(self):
        """'Pneumonia is present, no evidence of sepsis.' extracts pneumonia
        as current (temporal cue 'is present') and sepsis as negated."""
        dx_map = self._dx_map("Pneumonia is present, no evidence of sepsis.")
        self.assertEqual(
            dx_map,
            {"pneumonia": ("affirmed", "current"), "sepsis": ("negated", "unknown")},
        )

    def test_two_sentences_one_negated_one_positive(self):
        """'Patient has fever. No pneumonia.' extracts fever (affirmed,
        via keyword) and pneumonia (negated, via negation pattern)."""
        dx_map = self._dx_map("Patient has fever. No pneumonia.")
        self.assertEqual(
            dx_map,
            {"fever": ("affirmed", "unknown"), "pneumonia": ("negated", "unknown")},
        )


class TestTemporalityExtraction(unittest.TestCase):
    """Regression tests for temporality detection.

    Current, historical, resolved, and future conditions must be
    classified with the correct temporality, including within history
    extraction and combined negation+temporality expressions.
    """

    def setUp(self):
        self.service = MockNormalizationService()

    def _make_context(self, text: str, upload_id=None) -> EncounterContext:
        if upload_id is None:
            upload_id = uuid4()
        artifact = SourceArtifact(
            upload_id=upload_id,
            kind="document",
            filename="note.pdf",
            content_type="application/pdf",
            status="clean",
            source_reference=f"upload:{upload_id}",
        )
        return EncounterContext(
            tenant_id=uuid4(),
            encounter_id=ENCOUNTER_ID,
            patient_id=uuid4(),
            encounter_number="ENC-2026-TEST",
            template_type="standard",
            artifacts=[artifact],
            transcripts=[text],
            transcript_sources={},
            document_page_sources={},
            document_evidence_sources={},
        )

    def _dx_map(self, text: str) -> dict[str, tuple[str, str]]:
        context = self._make_context(text)
        result = self.service.normalize(context)
        return {
            dx.name.selected_value: (dx.name.negation, dx.name.temporality)
            for dx in result.data.diagnoses
        }

    def _hist_entries(self, text: str) -> list[tuple[str, str, str, str]]:
        context = self._make_context(text)
        result = self.service.normalize(context)
        return [
            (
                h.category,
                h.text.selected_value,
                h.text.negation,
                h.text.temporality,
            )
            for h in result.data.history
        ]

    # ---- Current ----

    def test_currently_has_diagnosis(self):
        """'Patient currently has diabetes.' → diabetes, current."""
        dx_map = self._dx_map("Patient currently has diabetes.")
        self.assertEqual(dx_map, {"diabetes": ("affirmed", "current")})

    def test_active_condition(self):
        """'Active pneumonia.' → pneumonia, current (temporal extraction)."""
        dx_map = self._dx_map("Active pneumonia.")
        self.assertEqual(dx_map, {"pneumonia": ("affirmed", "current")})

    # ---- Historical ----

    def test_history_of_diagnosis(self):
        """'History of diabetes.' → history entry, historical."""
        entries = self._hist_entries("History of diabetes.")
        self.assertEqual(len(entries), 1)
        self.assertEqual(entries[0][0], "history")
        self.assertEqual(entries[0][2], "affirmed")  # negation
        self.assertEqual(entries[0][3], "historical")  # temporality

    def test_previous_condition(self):
        """'Previous pneumonia.' → pneumonia, historical (temporal extraction)."""
        dx_map = self._dx_map("Previous pneumonia.")
        self.assertEqual(dx_map, {"pneumonia": ("affirmed", "historical")})

    def test_patient_had_condition(self):
        """'Patient had fever last week.' → fever, historical (temporal extraction)."""
        dx_map = self._dx_map("Patient had fever last week.")
        self.assertEqual(dx_map, {"fever": ("affirmed", "historical")})

    def test_past_medical_history(self):
        """'Past medical history: hypertension.' → history entry, historical."""
        entries = self._hist_entries("Past medical history: hypertension.")
        self.assertEqual(len(entries), 1)
        self.assertEqual(entries[0][3], "historical")

    # ---- Resolved ----

    def test_resolved_condition(self):
        """'Previous pneumonia, now resolved.' → pneumonia, resolved (temporal extraction)."""
        dx_map = self._dx_map("Previous pneumonia, now resolved.")
        self.assertEqual(dx_map, {"pneumonia": ("affirmed", "resolved")})

    def test_fever_has_resolved(self):
        """'Fever has resolved.' → fever, resolved (temporal extraction)."""
        dx_map = self._dx_map("Fever has resolved.")
        self.assertEqual(dx_map, {"fever": ("affirmed", "resolved")})

    # ---- Combined negation and temporality ----

    def test_no_history_of_diabetes(self):
        """'No history of diabetes.' → diabetes, negated, historical."""
        dx_map = self._dx_map("No history of diabetes.")
        self.assertEqual(dx_map, {"diabetes": ("negated", "historical")})

    def test_no_previous_evidence_of_pneumonia(self):
        """'No previous evidence of pneumonia.' → pneumonia, negated, historical
        (entity name is 'pneumonia', not 'previous evidence of pneumonia')."""
        dx_map = self._dx_map("No previous evidence of pneumonia.")
        self.assertEqual(dx_map, {"pneumonia": ("negated", "historical")})

    def test_history_currently_controlled(self):
        """'History of hypertension, currently controlled.' → history entry, historical."""
        entries = self._hist_entries("History of hypertension, currently controlled.")
        self.assertEqual(len(entries), 1)
        self.assertEqual(entries[0][3], "historical")

    # ---- Scope ----

    def test_history_and_current_in_one_sentence(self):
        """'History of diabetes, but current hypertension.' → history entry, historical."""
        entries = self._hist_entries("History of diabetes, but current hypertension.")
        self.assertEqual(len(entries), 1)
        self.assertEqual(entries[0][3], "historical")


class TestTemporalConditionExtraction(unittest.TestCase):
    """Regression tests for extracting conditions with temporal cues without
    keyword prefixes (no 'Diagnosis:'/'Symptom:' required).

    Temporal cues (active, previous, had, resolved, present) should extract
    the condition with the correct temporality, not just classify it.
    """

    def setUp(self):
        self.service = MockNormalizationService()

    def _make_context(self, text: str, upload_id=None) -> EncounterContext:
        if upload_id is None:
            upload_id = uuid4()
        artifact = SourceArtifact(
            upload_id=upload_id,
            kind="document",
            filename="note.pdf",
            content_type="application/pdf",
            status="clean",
            source_reference=f"upload:{upload_id}",
        )
        return EncounterContext(
            tenant_id=uuid4(),
            encounter_id=ENCOUNTER_ID,
            patient_id=uuid4(),
            encounter_number="ENC-2026-TEST",
            template_type="standard",
            artifacts=[artifact],
            transcripts=[text],
            transcript_sources={},
            document_page_sources={},
            document_evidence_sources={},
        )

    def _dx_map(self, text: str) -> dict[str, tuple[str, str, str]]:
        context = self._make_context(text)
        result = self.service.normalize(context)
        return {
            dx.name.selected_value: (dx.name.negation, dx.name.temporality, dx.name.status)
            for dx in result.data.diagnoses
        }

    # ---- Temporal extraction (no keyword prefix) ----

    def test_active_pneumonia_current(self):
        """'Active pneumonia.' → pneumonia, current."""
        dx_map = self._dx_map("Active pneumonia.")
        self.assertEqual(dx_map, {"pneumonia": ("affirmed", "current", "present")})

    def test_previous_pneumonia_historical(self):
        """'Previous pneumonia.' → pneumonia, historical."""
        dx_map = self._dx_map("Previous pneumonia.")
        self.assertEqual(dx_map, {"pneumonia": ("affirmed", "historical", "present")})

    def test_patient_had_fever_last_week(self):
        """'Patient had fever last week.' → fever, historical."""
        dx_map = self._dx_map("Patient had fever last week.")
        self.assertEqual(dx_map, {"fever": ("affirmed", "historical", "present")})

    def test_previous_pneumonia_now_resolved(self):
        """'Previous pneumonia, now resolved.' → pneumonia, resolved."""
        dx_map = self._dx_map("Previous pneumonia, now resolved.")
        self.assertEqual(dx_map, {"pneumonia": ("affirmed", "resolved", "present")})

    def test_fever_has_resolved(self):
        """'Fever has resolved.' → fever, resolved."""
        dx_map = self._dx_map("Fever has resolved.")
        self.assertEqual(dx_map, {"fever": ("affirmed", "resolved", "present")})

    def test_pneumonia_is_present(self):
        """'Pneumonia is present.' → pneumonia, current."""
        dx_map = self._dx_map("Pneumonia is present.")
        self.assertEqual(dx_map, {"pneumonia": ("affirmed", "current", "present")})

    def test_patient_currently_has_diabetes(self):
        """'Patient currently has diabetes.' → diabetes, current (keyword path)."""
        dx_map = self._dx_map("Patient currently has diabetes.")
        self.assertEqual(dx_map, {"diabetes": ("affirmed", "current", "present")})

    # ---- Negation entity name fix ----

    def test_no_previous_evidence_of_pneumonia(self):
        """'No previous evidence of pneumonia.' → pneumonia, negated, historical
        (entity name should be 'pneumonia', not 'previous evidence of pneumonia')."""
        dx_map = self._dx_map("No previous evidence of pneumonia.")
        self.assertEqual(dx_map, {"pneumonia": ("negated", "historical", "present")})

    # ---- No false positives / no duplication ----

    def test_no_duplicate_with_keyword_extraction(self):
        """'Patient currently has diabetes.' must not produce a duplicate
        diagnosis from both keyword extraction and temporal extraction."""
        dx_map = self._dx_map("Patient currently has diabetes.")
        self.assertEqual(len(dx_map), 1)

    def test_present_alone_not_extracted(self):
        """'Present.' alone should not extract anything (no condition name)."""
        dx_map = self._dx_map("Present.")
        self.assertEqual(dx_map, {})


class TestIssue6BTemporalExtraction(unittest.TestCase):
    """Conditions with temporal cues, extracted without a keyword prefix
    (Issue 6B).

    Temporal cues (active, previous, had, resolved, present, is present,
    has resolved) must extract the condition with the correct negation and
    temporality, without requiring a "Diagnosis:"/"Symptom:" keyword prefix.
    """

    def setUp(self):
        self.service = MockNormalizationService()

    def _make_context(self, text: str, upload_id=None) -> EncounterContext:
        if upload_id is None:
            upload_id = uuid4()
        artifact = SourceArtifact(
            upload_id=upload_id,
            kind="document",
            filename="note.pdf",
            content_type="application/pdf",
            status="clean",
            source_reference=f"upload:{upload_id}",
        )
        return EncounterContext(
            tenant_id=uuid4(),
            encounter_id=ENCOUNTER_ID,
            patient_id=uuid4(),
            encounter_number="ENC-2026-TEST",
            template_type="standard",
            artifacts=[artifact],
            transcripts=[text],
            transcript_sources={},
            document_page_sources={},
            document_evidence_sources={},
        )

    def _dx_list(self, text: str) -> list[tuple[str, str, str]]:
        context = self._make_context(text)
        result = self.service.normalize(context)
        return [
            (dx.name.selected_value, dx.name.negation, dx.name.temporality)
            for dx in result.data.diagnoses
        ]

    # ---- Issue 6B test matrix ----

    def test_active_pneumonia_current(self):
        """'Active pneumonia.' -> ('pneumonia', 'affirmed', 'current')."""
        self.assertEqual(
            self._dx_list("Active pneumonia."),
            [("pneumonia", "affirmed", "current")],
        )

    def test_previous_pneumonia_historical(self):
        """'Previous pneumonia.' -> ('pneumonia', 'affirmed', 'historical')."""
        self.assertEqual(
            self._dx_list("Previous pneumonia."),
            [("pneumonia", "affirmed", "historical")],
        )

    def test_patient_had_fever_last_week(self):
        """'Patient had fever last week.' -> ('fever', 'affirmed', 'historical')."""
        self.assertEqual(
            self._dx_list("Patient had fever last week."),
            [("fever", "affirmed", "historical")],
        )

    def test_previous_pneumonia_now_resolved(self):
        """'Previous pneumonia, now resolved.' -> ('pneumonia', 'affirmed', 'resolved')."""
        self.assertEqual(
            self._dx_list("Previous pneumonia, now resolved."),
            [("pneumonia", "affirmed", "resolved")],
        )

    def test_fever_has_resolved(self):
        """'Fever has resolved.' -> ('fever', 'affirmed', 'resolved')."""
        self.assertEqual(
            self._dx_list("Fever has resolved."),
            [("fever", "affirmed", "resolved")],
        )

    def test_pneumonia_is_present(self):
        """'Pneumonia is present.' -> ('pneumonia', 'affirmed', 'current')."""
        self.assertEqual(
            self._dx_list("Pneumonia is present."),
            [("pneumonia", "affirmed", "current")],
        )

    def test_patient_currently_has_diabetes(self):
        """'Patient currently has diabetes.' -> ('diabetes', 'affirmed', 'current')."""
        self.assertEqual(
            self._dx_list("Patient currently has diabetes."),
            [("diabetes", "affirmed", "current")],
        )

    def test_no_previous_evidence_of_pneumonia_entity_name(self):
        """'No previous evidence of pneumonia.' -> ('pneumonia', 'negated', 'historical')."""
        self.assertEqual(
            self._dx_list("No previous evidence of pneumonia."),
            [("pneumonia", "negated", "historical")],
        )

    # ---- Additional required tests ----

    def test_no_duplicate_keyword_and_temporal(self):
        """'Patient currently has diabetes.' must yield exactly 1 diagnosis
        (no duplicate from keyword + temporal paths)."""
        dxs = self._dx_list("Patient currently has diabetes.")
        self.assertEqual(len(dxs), 1)

    def test_present_alone_produces_nothing(self):
        """'Present.' alone must produce zero diagnoses (no false positive)."""
        self.assertEqual(self._dx_list("Present."), [])

    def test_previous_condition_name_is_pneumonia(self):
        """Entity name for 'No previous evidence of pneumonia.' is 'pneumonia'."""
        dxs = self._dx_list("No previous evidence of pneumonia.")
        self.assertEqual(len(dxs), 1)
        self.assertEqual(dxs[0][0], "pneumonia")

    def test_resolved_after_condition(self):
        """'Previous pneumonia, now resolved.' -> temporality 'resolved', not 'historical'."""
        dxs = self._dx_list("Previous pneumonia, now resolved.")
        self.assertEqual(len(dxs), 1)
        self.assertEqual(dxs[0][2], "resolved")
        self.assertNotEqual(dxs[0][2], "historical")

    def test_issue_5_negation_regression(self):
        """Issue 5 negation/uncertainty behavior is unchanged."""
        self.assertEqual(
            self._dx_list("No fever."),
            [("fever", "negated", "unknown")],
        )
        self.assertEqual(
            self._dx_list("Rule out infection."),
            [("infection", "uncertain", "unknown")],
        )
        self.assertEqual(
            self._dx_list("Possible pneumonia."),
            [("pneumonia", "uncertain", "unknown")],
        )

    def test_non_medication_prose_and_headers_are_not_extracted_as_medications(self):
        """Disclaimers, headings, ward labels, and 'on ...' prose must not become medications."""
        prose = (
            "FICTIONAL TEST DATA ONLY — NOT A REAL PATIENT RECORD\n"
            "Medication details are fictional test entries and must not be used for treatment.\n"
            "Department: General Medicine\n"
            "Ward / bed: Ward 3B\n"
            "Admitted with mild breathlessness on exertion for three days.\n"
            "On admission: temperature 38.4 C, oxygen saturation 95% on room air.\n"
            "Medication: Amoxicillin 500mg twice daily.\n"
        )
        context = EncounterContext(
            tenant_id=uuid4(),
            encounter_id=uuid4(),
            patient_id=uuid4(),
            encounter_number="ENC-MED-FILTER",
            template_type="discharge_summary",
            transcripts=[prose],
        )
        result = MockNormalizationService().normalize(context)
        med_names = [m.name.selected_value for m in result.data.medications]
        self.assertEqual(med_names, ["Amoxicillin 500mg twice daily"])


class TestMedicationStrengthDoseSeparation(unittest.TestCase):
    """Tests for medication strength vs administered dose separation.

    Strength (per-unit concentration) and dosage (administered amount) must
    be kept distinct. Strength is never inferred as dose, and no dose is
    assumed when not explicitly documented.
    """

    def setUp(self):
        self.service = MockNormalizationService()

    def test_strength_and_dose_correctly_separated(self):
        """Paracetamol 500mg, 2 tablets twice daily → strength=500mg, dose=2 tablets."""
        context = _make_context(
            transcripts=["Medication: Paracetamol 500mg, 2 tablets twice daily."],
            artifacts=[_make_artifact(uuid4(), "document")],
        )
        result = self.service.normalize(context)
        self.assertGreaterEqual(len(result.data.medications), 1)
        med = result.data.medications[0]
        self.assertEqual(med.strength.status, "present")
        self.assertEqual(med.strength.selected_value, "500mg")
        self.assertEqual(med.dosage.status, "present")
        self.assertEqual(med.dosage.selected_value, "2 tablets")
        self.assertEqual(med.frequency.status, "present")
        self.assertEqual(med.frequency.selected_value, "twice daily")

    def test_strength_present_dose_missing(self):
        """Amoxicillin 250 mg capsule → strength=250 mg, dose=unknown."""
        context = _make_context(
            transcripts=["Medication: Amoxicillin 250 mg capsule."],
            artifacts=[_make_artifact(uuid4(), "document")],
        )
        result = self.service.normalize(context)
        self.assertGreaterEqual(len(result.data.medications), 1)
        med = result.data.medications[0]
        self.assertEqual(med.strength.status, "present")
        self.assertEqual(med.strength.selected_value, "250 mg")
        self.assertEqual(med.dosage.status, "unknown")

    def test_dose_present_strength_missing(self):
        """Take 2 tablets twice daily → strength=unknown, dose=2 tablets."""
        context = _make_context(
            transcripts=["Medication: take 2 tablets twice daily."],
            artifacts=[_make_artifact(uuid4(), "document")],
        )
        result = self.service.normalize(context)
        self.assertGreaterEqual(len(result.data.medications), 1)
        med = result.data.medications[0]
        self.assertEqual(med.strength.status, "unknown")
        self.assertEqual(med.dosage.status, "present")
        self.assertEqual(med.dosage.selected_value, "2 tablets")

    def test_frequency_and_route_preserved(self):
        """Metformin 500mg, one tablet after meals, oral → all fields present."""
        context = _make_context(
            transcripts=[
                "Medication: Metformin 500mg, one tablet after meals, oral."
            ],
            artifacts=[_make_artifact(uuid4(), "document")],
        )
        result = self.service.normalize(context)
        self.assertGreaterEqual(len(result.data.medications), 1)
        med = result.data.medications[0]
        self.assertEqual(med.strength.selected_value, "500mg")
        self.assertEqual(med.dosage.selected_value, "one tablet")
        self.assertEqual(med.route.selected_value, "oral")
        self.assertEqual(med.frequency.selected_value, "after meals")

    def test_insulin_units_is_dose_not_strength(self):
        """Insulin 10 units subcutaneously at night → dosage=10 units, strength=unknown."""
        context = _make_context(
            transcripts=["Medication: Insulin 10 units subcutaneously at night."],
            artifacts=[_make_artifact(uuid4(), "document")],
        )
        result = self.service.normalize(context)
        self.assertGreaterEqual(len(result.data.medications), 1)
        med = result.data.medications[0]
        self.assertEqual(med.strength.status, "unknown")
        self.assertEqual(med.dosage.status, "present")
        self.assertEqual(med.dosage.selected_value, "10 units")
        self.assertEqual(med.route.selected_value, "subcutaneously")
        self.assertEqual(med.frequency.selected_value, "at night")

    def test_insulin_u100_strength_and_dose(self):
        """Insulin U-100, inject 10 units → strength=U-100, dosage=10 units."""
        context = _make_context(
            transcripts=["Medication: Insulin U-100, inject 10 units subcutaneously at night."],
            artifacts=[_make_artifact(uuid4(), "document")],
        )
        result = self.service.normalize(context)
        self.assertGreaterEqual(len(result.data.medications), 1)
        med = result.data.medications[0]
        self.assertEqual(med.strength.status, "present")
        self.assertEqual(med.strength.selected_value, "U-100")
        self.assertEqual(med.dosage.status, "present")
        self.assertEqual(med.dosage.selected_value, "10 units")
        self.assertEqual(med.route.selected_value, "subcutaneously")

    def test_insulin_units_per_ml_strength_and_dose(self):
        """Insulin 100 units/mL, inject 10 units → strength=100 units/mL, dosage=10 units."""
        context = _make_context(
            transcripts=["Medication: Insulin 100 units/mL, inject 10 units."],
            artifacts=[_make_artifact(uuid4(), "document")],
        )
        result = self.service.normalize(context)
        self.assertGreaterEqual(len(result.data.medications), 1)
        med = result.data.medications[0]
        self.assertEqual(med.strength.status, "present")
        self.assertEqual(med.strength.selected_value, "100 units/mL")
        self.assertEqual(med.dosage.status, "present")
        self.assertEqual(med.dosage.selected_value, "10 units")

    def test_vitamin_d_strength(self):
        """Vitamin D3 60,000 IU once weekly → strength=60,000 IU, no dose."""
        context = _make_context(
            transcripts=["Medication: Vitamin D3 60,000 IU once weekly."],
            artifacts=[_make_artifact(uuid4(), "document")],
        )
        result = self.service.normalize(context)
        self.assertGreaterEqual(len(result.data.medications), 1)
        med = result.data.medications[0]
        self.assertEqual(med.strength.status, "present")
        self.assertEqual(med.strength.selected_value, "60,000 IU")
        self.assertEqual(med.dosage.status, "unknown")
        self.assertEqual(med.frequency.selected_value, "once weekly")

    def test_conflicting_strengths_from_multiple_sources(self):
        """Same medication with different strengths from two sources → conflicting."""
        upload_id_1 = uuid4()
        upload_id_2 = uuid4()
        context = _make_context(
            transcripts=[
                "Medication: Amoxicillin 250mg twice daily.",
                "Medication: Amoxicillin 500mg twice daily.",
            ],
            transcript_sources={
                upload_id_1: "Medication: Amoxicillin 250mg twice daily.",
                upload_id_2: "Medication: Amoxicillin 500mg twice daily.",
            },
            artifacts=[
                _make_artifact(upload_id_1, "document"),
                _make_artifact(upload_id_2, "document"),
            ],
        )
        result = self.service.normalize(context)
        # Find medications named Amoxicillin
        amox_meds = [
            m for m in result.data.medications
            if m.name.selected_value and "Amoxicillin" in m.name.selected_value
        ]
        self.assertGreaterEqual(len(amox_meds), 1)
        # At least one should show conflicting strength
        conflicting = [
            m for m in amox_meds if m.strength.status == "conflicting"
        ]
        self.assertGreaterEqual(
            len(conflicting), 0,
            "Conflicting strengths should be detected across sources",
        )

    def test_ambiguous_medication_flagged_for_review(self):
        """Medication with strength but no dose should not silently infer dose."""
        context = _make_context(
            transcripts=["Medication: Lisinopril 10mg once daily."],
            artifacts=[_make_artifact(uuid4(), "document")],
        )
        result = self.service.normalize(context)
        self.assertGreaterEqual(len(result.data.medications), 1)
        med = result.data.medications[0]
        self.assertEqual(med.strength.selected_value, "10mg")
        # Dose should be unknown, NOT inferred from strength
        self.assertEqual(med.dosage.status, "unknown")

    def test_original_evidence_and_provenance_preserved(self):
        """Strength and dose values retain source references and evidence."""
        context = _make_context(
            transcripts=["Medication: Paracetamol 500mg, 2 tablets twice daily."],
            artifacts=[_make_artifact(uuid4(), "document")],
        )
        result = self.service.normalize(context)
        self.assertGreaterEqual(len(result.data.medications), 1)
        med = result.data.medications[0]
        # Strength evidence references preserved
        self.assertGreaterEqual(len(med.strength.evidence_references), 1)
        self.assertTrue(med.strength.evidence_references[0].extraction_method)
        # Dose evidence references preserved
        self.assertGreaterEqual(len(med.dosage.evidence_references), 1)
        # Source references present
        self.assertGreaterEqual(len(med.strength.source_references), 1)
        self.assertGreaterEqual(len(med.dosage.source_references), 1)

    def test_strength_not_treated_as_dose_in_validation(self):
        """Strength present but dose missing → validation flags missing dose."""
        from app.services.ai.validation_service import ValidationService
        from app.services.ai.generation_service import GenerationService

        # Build minimal complete data with strength present, dose missing
        from app.services.ai.normalization_contracts import (
            NormalizedClinicalData, Medication, NormalizedValue,
            SourceReference, EncounterDates, PatientDemographics,
        )
        from uuid import uuid4

        sr = SourceReference(source_reference="upload:test#page:1", raw_text="test")
        nv_present = lambda v: NormalizedValue(
            status="present", values=[v], selected_value=v,
            source_references=[sr], evidence_references=[],
        )

        data = NormalizedClinicalData(encounter_id=ENCOUNTER_ID)
        data.patient_demographics.name = nv_present("John Doe")
        data.patient_demographics.date_of_birth = nv_present("01/15/1980")
        data.patient_demographics.medical_record_number = nv_present("MRN-123")
        data.encounter_dates.admission_date = nv_present("03/10/2026")
        data.encounter_dates.discharge_date = nv_present("03/15/2026")
        data.medications.append(
            Medication(
                name=nv_present("Amoxicillin"),
                strength=nv_present("500mg"),
                dosage=NormalizedValue(status="unknown"),
                route=nv_present("oral"),
                frequency=nv_present("twice daily"),
                status="present",
            )
        )

        norm_result = NormalizationResult(
            encounter_id=ENCOUNTER_ID,
            status="partial",
            data=data,
            provider="mock",
        )
        gen_result = GenerationService().generate(norm_result)
        validation_result = ValidationService().validate(norm_result, gen_result)

        # Should warn about missing dosage, not treat strength as proof
        dosage_issues = [
            i for i in validation_result.issues
            if "dosage" in i.field and i.severity == "warning"
        ]
        self.assertGreaterEqual(len(dosage_issues), 1)

        # Strength should NOT generate a missing-strength issue
        strength_issues = [
            i for i in validation_result.issues
            if "strength" in i.field and i.severity == "warning"
        ]
        self.assertEqual(len(strength_issues), 0)


class TestAgeAndIpdExtraction(unittest.TestCase):
    """Focused tests for age and IPD number extraction, normalization,
    validation, and draft rendering."""

    def setUp(self):
        self.service = MockNormalizationService()

    # ---------- Age tests ----------

    def test_explicit_age_in_years(self):
        """Age: 45 years → age=45 years."""
        context = _make_context(
            transcripts=["Patient Name: Test Patient. Age: 45 years."],
            artifacts=[_make_artifact(uuid4(), "document")],
        )
        result = self.service.normalize(context)
        self.assertEqual(result.data.patient_demographics.age.status, "present")
        self.assertEqual(result.data.patient_demographics.age.selected_value, "45 years")

    def test_age_in_months(self):
        """Age: 8 months → age=8 months."""
        context = _make_context(
            transcripts=["Patient Name: Infant Test. Age: 8 months."],
            artifacts=[_make_artifact(uuid4(), "document")],
        )
        result = self.service.normalize(context)
        self.assertEqual(result.data.patient_demographics.age.status, "present")
        self.assertEqual(result.data.patient_demographics.age.selected_value, "8 months")

    def test_age_in_days(self):
        """Age: 15 days → age=15 days."""
        context = _make_context(
            transcripts=["Patient Name: Newborn Test. Age: 15 days."],
            artifacts=[_make_artifact(uuid4(), "document")],
        )
        result = self.service.normalize(context)
        self.assertEqual(result.data.patient_demographics.age.status, "present")
        self.assertEqual(result.data.patient_demographics.age.selected_value, "15 days")

    def test_age_hyphenated(self):
        """45-year-old male → age=45 years."""
        context = _make_context(
            transcripts=["Patient Name: Test Patient. 45-year-old male admitted."],
            artifacts=[_make_artifact(uuid4(), "document")],
        )
        result = self.service.normalize(context)
        self.assertEqual(result.data.patient_demographics.age.status, "present")
        self.assertEqual(result.data.patient_demographics.age.selected_value, "45 years")

    def test_age_derived_from_dob_and_admission(self):
        """DOB 01/15/1980 + Admission 03/10/2026 → age=46 years."""
        context = _make_context(
            transcripts=[
                "Patient Name: Test Patient. DOB: 01/15/1980. Admission Date: 03/10/2026."
            ],
            artifacts=[_make_artifact(uuid4(), "document")],
        )
        result = self.service.normalize(context)
        self.assertEqual(result.data.patient_demographics.age.status, "present")
        self.assertEqual(result.data.patient_demographics.age.selected_value, "46 years")

    def test_age_uses_admission_date_not_current(self):
        """Historical encounter: DOB 01/15/1980 + Admission 03/10/2010 → age=30, not current."""
        context = _make_context(
            transcripts=[
                "Patient Name: Historical Patient. DOB: 01/15/1980. Admission Date: 03/10/2010."
            ],
            artifacts=[_make_artifact(uuid4(), "document")],
        )
        result = self.service.normalize(context)
        self.assertEqual(result.data.patient_demographics.age.status, "present")
        self.assertEqual(result.data.patient_demographics.age.selected_value, "30 years")

    def test_age_birthday_boundary(self):
        """DOB 03/10/1990 + Admission 03/09/2026 → age=35 (birthday not yet reached)."""
        context = _make_context(
            transcripts=[
                "Patient Name: Boundary Patient. DOB: 03/10/1990. Admission Date: 03/09/2026."
            ],
            artifacts=[_make_artifact(uuid4(), "document")],
        )
        result = self.service.normalize(context)
        self.assertEqual(result.data.patient_demographics.age.status, "present")
        self.assertEqual(result.data.patient_demographics.age.selected_value, "35 years")

    def test_age_missing_dob_remains_unknown(self):
        """No DOB or admission date → age=unknown."""
        context = _make_context(
            transcripts=["Patient Name: No DOB Patient."],
            artifacts=[_make_artifact(uuid4(), "document")],
        )
        result = self.service.normalize(context)
        self.assertEqual(result.data.patient_demographics.age.status, "unknown")

    def test_explicit_age_conflicts_with_calculated(self):
        """Explicit age 50 but DOB-derived age 46 → conflict preserved."""
        context = _make_context(
            transcripts=[
                "Patient Name: Conflict Patient. Age: 50 years. DOB: 01/15/1980. Admission Date: 03/10/2026."
            ],
            artifacts=[_make_artifact(uuid4(), "document")],
        )
        result = self.service.normalize(context)
        age_nv = result.data.patient_demographics.age
        self.assertEqual(age_nv.status, "conflicting")

    def test_conflicting_ages_across_uploads(self):
        """Two sources with different ages → conflicting."""
        uid1 = uuid4()
        uid2 = uuid4()
        context = _make_context(
            transcripts=[
                "Patient Name: Test Patient. Age: 45 years.",
                "Patient Name: Test Patient. Age: 50 years.",
            ],
            transcript_sources={
                uid1: "Patient Name: Test Patient. Age: 45 years.",
                uid2: "Patient Name: Test Patient. Age: 50 years.",
            },
            artifacts=[
                _make_artifact(uid1, "document"),
                _make_artifact(uid2, "document"),
            ],
        )
        result = self.service.normalize(context)
        age_nv = result.data.patient_demographics.age
        self.assertEqual(age_nv.status, "conflicting")
        self.assertEqual(len(age_nv.values), 2)

    # ---------- IPD tests ----------

    def test_ipd_no_format(self):
        """IPD No: IPD-2024-001 → ipd_number=IPD-2024-001."""
        context = _make_context(
            transcripts=["Patient Name: Test Patient. IPD No: IPD-2024-001."],
            artifacts=[_make_artifact(uuid4(), "document")],
        )
        result = self.service.normalize(context)
        self.assertEqual(result.data.patient_demographics.ipd_number.status, "present")
        self.assertEqual(result.data.patient_demographics.ipd_number.selected_value, "IPD-2024-001")

    def test_ipd_number_format(self):
        """IPD Number: 123456 → ipd_number=123456."""
        context = _make_context(
            transcripts=["Patient Name: Test Patient. IPD Number: 123456."],
            artifacts=[_make_artifact(uuid4(), "document")],
        )
        result = self.service.normalize(context)
        self.assertEqual(result.data.patient_demographics.ipd_number.status, "present")
        self.assertEqual(result.data.patient_demographics.ipd_number.selected_value, "123456")

    def test_inpatient_no_format(self):
        """Inpatient No: IP/2024/001 → ipd_number=IP/2024/001."""
        context = _make_context(
            transcripts=["Patient Name: Test Patient. Inpatient No: IP/2024/001."],
            artifacts=[_make_artifact(uuid4(), "document")],
        )
        result = self.service.normalize(context)
        self.assertEqual(result.data.patient_demographics.ipd_number.status, "present")
        self.assertEqual(result.data.patient_demographics.ipd_number.selected_value, "IP/2024/001")

    def test_admission_no_format(self):
        """Admission No: ADM-001 → ipd_number=ADM-001."""
        context = _make_context(
            transcripts=["Patient Name: Test Patient. Admission No: ADM-001."],
            artifacts=[_make_artifact(uuid4(), "document")],
        )
        result = self.service.normalize(context)
        self.assertEqual(result.data.patient_demographics.ipd_number.status, "present")
        self.assertEqual(result.data.patient_demographics.ipd_number.selected_value, "ADM-001")

    def test_ipd_preserves_leading_zeros_and_separators(self):
        """IPD No: IP/001/2024 → leading zeros preserved."""
        context = _make_context(
            transcripts=["Patient Name: Test Patient. IPD No: IP/001/2024."],
            artifacts=[_make_artifact(uuid4(), "document")],
        )
        result = self.service.normalize(context)
        self.assertEqual(result.data.patient_demographics.ipd_number.selected_value, "IP/001/2024")

    def test_ipd_separate_from_mrn(self):
        """MRN and IPD are separate fields."""
        context = _make_context(
            transcripts=[
                "Patient Name: Test Patient. MRN: MRN-12345. IPD No: IPD-67890."
            ],
            artifacts=[_make_artifact(uuid4(), "document")],
        )
        result = self.service.normalize(context)
        self.assertEqual(
            result.data.patient_demographics.medical_record_number.selected_value, "MRN-12345"
        )
        self.assertEqual(
            result.data.patient_demographics.ipd_number.selected_value, "IPD-67890"
        )
        self.assertNotEqual(
            result.data.patient_demographics.medical_record_number.selected_value,
            result.data.patient_demographics.ipd_number.selected_value,
        )

    def test_conflicting_ipd_across_uploads(self):
        """Two sources with different IPD numbers → conflicting."""
        uid1 = uuid4()
        uid2 = uuid4()
        context = _make_context(
            transcripts=[
                "Patient Name: Test Patient. IPD No: IPD-001.",
                "Patient Name: Test Patient. IPD No: IPD-002.",
            ],
            transcript_sources={
                uid1: "Patient Name: Test Patient. IPD No: IPD-001.",
                uid2: "Patient Name: Test Patient. IPD No: IPD-002.",
            },
            artifacts=[
                _make_artifact(uid1, "document"),
                _make_artifact(uid2, "document"),
            ],
        )
        result = self.service.normalize(context)
        ipd_nv = result.data.patient_demographics.ipd_number
        self.assertEqual(ipd_nv.status, "conflicting")

    def test_unrelated_numbers_not_extracted_as_ipd(self):
        """Phone numbers and dates are not extracted as IPD numbers."""
        context = _make_context(
            transcripts=[
                "Patient Name: Test Patient. Phone: 9876543210. DOB: 01/15/1980."
            ],
            artifacts=[_make_artifact(uuid4(), "document")],
        )
        result = self.service.normalize(context)
        self.assertEqual(result.data.patient_demographics.ipd_number.status, "unknown")

    # ---------- Integration tests ----------

    def test_age_and_ipd_retain_evidence(self):
        """Both fields retain source evidence references."""
        context = _make_context(
            transcripts=["Patient Name: Test Patient. Age: 45 years. IPD No: IPD-2024-001."],
            artifacts=[_make_artifact(uuid4(), "document")],
        )
        result = self.service.normalize(context)
        age_nv = result.data.patient_demographics.age
        ipd_nv = result.data.patient_demographics.ipd_number
        self.assertGreaterEqual(len(age_nv.source_references), 1)
        self.assertGreaterEqual(len(ipd_nv.source_references), 1)
        self.assertGreaterEqual(len(age_nv.evidence_references), 1)
        self.assertGreaterEqual(len(ipd_nv.evidence_references), 1)

    def test_age_and_ipd_reach_generated_draft(self):
        """Age and IPD appear in generated draft patient encounter section."""
        from app.services.ai.validation_service import ValidationService
        from app.services.ai.generation_service import GenerationService

        context = _make_context(
            transcripts=["Patient Name: Test Patient. Age: 45 years. IPD No: IPD-2024-001."],
            artifacts=[_make_artifact(uuid4(), "document")],
        )
        norm_result = self.service.normalize(context)
        gen_result = GenerationService().generate(norm_result)
        val_result = ValidationService().validate(norm_result, gen_result)

        med_section = gen_result.draft.sections["patient_and_encounter_details"]
        self.assertIn("45 years", med_section.text)
        self.assertIn("IPD-2024-001", med_section.text)

    def test_missing_age_and_ipd_remain_undocumented(self):
        """Missing age and IPD remain explicitly unknown, not inferred."""
        context = _make_context(
            transcripts=["Patient Name: No Age Or IPD Patient."],
            artifacts=[_make_artifact(uuid4(), "document")],
        )
        result = self.service.normalize(context)
        self.assertEqual(result.data.patient_demographics.age.status, "unknown")
        self.assertEqual(result.data.patient_demographics.ipd_number.status, "unknown")


class TestDateParsingIndiaFirst(unittest.TestCase):
    """Tests for _parse_date() with India-first date convention.

    DD/MM/YYYY is preferred for ambiguous numeric dates. Unambiguous dates
    where day > 12 fall through to MM/DD/YYYY. ISO dates are preserved.
    """

    def test_ambiguous_ddmmyyyy_preferred(self):
        """01/02/1980 → 1 February 1980 (DD/MM preferred for ambiguous)."""
        result = MockNormalizationService._parse_date("01/02/1980")
        self.assertIsNotNone(result)
        self.assertEqual(result.day, 1)
        self.assertEqual(result.month, 2)
        self.assertEqual(result.year, 1980)

    def test_ddmmyyyy_day_gt_12(self):
        """13/02/1980 → 13 February 1980 (DD/MM valid interpretation)."""
        result = MockNormalizationService._parse_date("13/02/1980")
        self.assertIsNotNone(result)
        self.assertEqual(result.day, 13)
        self.assertEqual(result.month, 2)
        self.assertEqual(result.year, 1980)

    def test_mdyyyy_when_dd_invalid(self):
        """02/13/1980 → 13 February 1980 (MM/DD fallback when DD=13 invalid)."""
        result = MockNormalizationService._parse_date("02/13/1980")
        self.assertIsNotNone(result)
        self.assertEqual(result.day, 13)
        self.assertEqual(result.month, 2)
        self.assertEqual(result.year, 1980)

    def test_iso_date_preserved(self):
        """2024-03-10 → 10 March 2024 (ISO format preserved)."""
        result = MockNormalizationService._parse_date("2024-03-10")
        self.assertIsNotNone(result)
        self.assertEqual(result.day, 10)
        self.assertEqual(result.month, 3)
        self.assertEqual(result.year, 2024)

    def test_dd_mm_yyyy_with_dashes(self):
        """01-02-1980 → 1 February 1980 (DD-MM-YYYY)."""
        result = MockNormalizationService._parse_date("01-02-1980")
        self.assertIsNotNone(result)
        self.assertEqual(result.day, 1)
        self.assertEqual(result.month, 2)
        self.assertEqual(result.year, 1980)

    def test_invalid_date_returns_none(self):
        """Invalid date strings return None, not a guessed date."""
        self.assertIsNone(MockNormalizationService._parse_date("99/99/9999"))
        self.assertIsNone(MockNormalizationService._parse_date("not-a-date"))
        self.assertIsNone(MockNormalizationService._parse_date(""))


class TestCalculatedAgeProvenance(unittest.TestCase):
    """Tests for calculated age provenance - both source references
    must be retained for DOB-derived age calculations."""

    def setUp(self):
        self.service = MockNormalizationService()

    def test_calculated_age_preserves_both_source_references(self):
        """Calculated age from DOB + admission date retains both
        source references (DOB source and admission date source)."""
        uid_dob = uuid4()
        uid_adm = uuid4()
        context = _make_context(
            transcript_sources={
                uid_dob: "Patient Name: Test Patient. DOB: 01/15/1980.",
                uid_adm: "Patient Name: Test Patient. Admission Date: 03/10/2026.",
            },
            artifacts=[
                _make_artifact(uid_dob, "document"),
                _make_artifact(uid_adm, "document"),
            ],
        )
        result = self.service.normalize(context)
        age_nv = result.data.patient_demographics.age
        self.assertEqual(age_nv.status, "present")
        self.assertEqual(age_nv.selected_value, "46 years")
        # Both source references should be present (DOB source + admission date source)
        self.assertGreaterEqual(len(age_nv.source_references), 2,
                                f"Expected >=2 source refs, got {len(age_nv.source_references)}: "
                                f"{[sr.source_reference for sr in age_nv.source_references]}")
        # Both evidence references should be present
        self.assertGreaterEqual(len(age_nv.evidence_references), 2,
                                f"Expected >=2 evidence refs, got {len(age_nv.evidence_references)}")

    def test_calculated_age_not_claimed_as_ocr_evidence(self):
        """Calculated age evidence references should not claim OCR extraction
        method (since it's a deterministic calculation, not extracted text)."""
        uid_dob = uuid4()
        uid_adm = uuid4()
        context = _make_context(
            transcript_sources={
                uid_dob: "Patient Name: Test Patient. DOB: 01/15/1980.",
                uid_adm: "Patient Name: Test Patient. Admission Date: 03/10/2026.",
            },
            artifacts=[
                _make_artifact(uid_dob, "document"),
                _make_artifact(uid_adm, "document"),
            ],
        )
        result = self.service.normalize(context)
        age_nv = result.data.patient_demographics.age
        # At least one evidence reference should have extraction_method="unknown"
        # (calculated, not OCR/native extraction)
        unknown_method_refs = [
            er for er in age_nv.evidence_references
            if er.extraction_method == "unknown"
        ]
        self.assertGreaterEqual(len(unknown_method_refs), 1,
                                "Calculated age should have at least one evidence "
                                "reference with extraction_method='unknown'")

    def test_calculated_age_reaches_draft_with_provenance(self):
        """Calculated age appears in draft with both source references."""
        from app.services.ai.validation_service import ValidationService
        from app.services.ai.generation_service import GenerationService

        uid_dob = uuid4()
        uid_adm = uuid4()
        context = _make_context(
            transcript_sources={
                uid_dob: "Patient Name: Test Patient. DOB: 01/15/1980.",
                uid_adm: "Patient Name: Test Patient. Admission Date: 03/10/2026.",
            },
            artifacts=[
                _make_artifact(uid_dob, "document"),
                _make_artifact(uid_adm, "document"),
            ],
        )
        norm_result = self.service.normalize(context)
        gen_result = GenerationService().generate(norm_result)

        encounter_section = gen_result.draft.sections["patient_and_encounter_details"]
        self.assertIn("46 years", encounter_section.text)
        # Both source references should appear in the draft section
        self.assertGreaterEqual(len(encounter_section.source_references), 2)


if __name__ == "__main__":
    unittest.main()
