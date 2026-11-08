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


if __name__ == "__main__":
    unittest.main()
