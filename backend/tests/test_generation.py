"""Unit tests for structured discharge-summary draft generation."""

from __future__ import annotations

import unittest
from uuid import uuid4

from app.services.ai.contracts import DraftSection, GenerationResult, StructuredDischargeDraft
from app.services.ai.generation_service import GenerationService, GenerationServiceInterface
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

ENCOUNTER_ID = uuid4()


def _make_nv(
    status: FindingStatus = "present",
    values: list[str] | None = None,
    selected_value: str | None = None,
    source_refs: list[SourceReference] | None = None,
) -> NormalizedValue:
    """Helper to create a NormalizedValue for testing."""
    if values is None:
        values = []
    if selected_value is not None and selected_value not in values:
        values = [selected_value]
    return NormalizedValue(
        status=status,
        values=values,
        selected_value=selected_value,
        source_references=source_refs or [],
    )


def _make_source_ref(upload_id: uuid4, raw_text: str = "source text") -> SourceReference:
    return SourceReference(source_reference=f"upload:{upload_id}", raw_text=raw_text)


def _make_full_normalized_data() -> NormalizedClinicalData:
    """Create a fully populated NormalizedClinicalData for testing."""
    upload_id = uuid4()
    sr = _make_source_ref(upload_id)

    data = NormalizedClinicalData(encounter_id=ENCOUNTER_ID)

    # Patient demographics
    data.patient_demographics.name = _make_nv("present", ["John Doe"], "John Doe", [sr])
    data.patient_demographics.date_of_birth = _make_nv(
        "present", ["01/15/1980"], "01/15/1980", [sr]
    )
    data.patient_demographics.gender = _make_nv("present", ["male"], "male", [sr])
    data.patient_demographics.medical_record_number = _make_nv(
        "present", ["MRN-12345"], "MRN-12345", [sr]
    )
    data.patient_demographics.age = _make_nv("present", ["45 years"], "45 years", [sr])
    data.patient_demographics.ipd_number = _make_nv(
        "present", ["IPD-2024-001"], "IPD-2024-001", [sr]
    )

    # Encounter dates
    data.encounter_dates.admission_date = _make_nv(
        "present", ["03/10/2026"], "03/10/2026", [sr]
    )
    data.encounter_dates.discharge_date = _make_nv(
        "present", ["03/15/2026"], "03/15/2026", [sr]
    )

    # Diagnoses
    data.diagnoses.append(
        Diagnosis(
            name=_make_nv("present", ["Pneumonia"], "Pneumonia", [sr]),
            code=_make_nv("present", ["J18.9"], "J18.9", [sr]),
            status="present",
        )
    )

    # History
    data.history.append(
        HistoryEntry(
            category="past_medical",
            text=_make_nv("present", ["Diabetes mellitus type 2"], "Diabetes mellitus type 2", [sr]),
        )
    )

    # Symptoms
    data.symptoms.append(
        Symptom(
            name=_make_nv("present", ["Chest pain"], "Chest pain", [sr]),
            onset=_make_nv("present", ["2 days ago"], "2 days ago", [sr]),
            severity=_make_nv("present", ["moderate"], "moderate", [sr]),
        )
    )

    # Examination findings
    data.examination_findings.append(
        ExaminationFinding(
            system="cardiovascular",
            finding=_make_nv("present", ["Normal heart sounds"], "Normal heart sounds", [sr]),
            status="present",
        )
    )

    # Investigations
    data.investigations.append(
        Investigation(
            name=_make_nv("present", ["WBC count"], "WBC count", [sr]),
            result=_make_nv("present", ["8.5"], "8.5", [sr]),
            unit=_make_nv("present", ["10^9/L"], "10^9/L", [sr]),
            reference_range=_make_nv("present", ["4.0-11.0"], "4.0-11.0", [sr]),
            status="present",
        )
    )

    # Procedures
    data.procedures.append(
        Procedure(
            name=_make_nv("present", ["Chest X-ray"], "Chest X-ray", [sr]),
            date=_make_nv("present", ["03/11/2026"], "03/11/2026", [sr]),
            status="present",
        )
    )

    # Medications
    data.medications.append(
        Medication(
            name=_make_nv("present", ["Amoxicillin"], "Amoxicillin", [sr]),
            strength=_make_nv("present", ["500mg"], "500mg", [sr]),
            dosage=_make_nv("present", ["500mg"], "500mg", [sr]),
            route=_make_nv("present", ["oral"], "oral", [sr]),
            frequency=_make_nv("present", ["twice daily"], "twice daily", [sr]),
            status="present",
        )
    )

    # Allergies
    data.allergies.append(
        Allergy(
            allergen=_make_nv("present", ["Penicillin"], "Penicillin", [sr]),
            reaction=_make_nv("present", ["rash"], "rash", [sr]),
            status="present",
        )
    )

    # Follow-up
    data.follow_up.append(
        FollowUpInstruction(
            text=_make_nv("present", ["Return in 2 weeks"], "Return in 2 weeks", [sr]),
            due_date=_make_nv("present", ["03/29/2026"], "03/29/2026", [sr]),
        )
    )

    data.source_references = [f"upload:{upload_id}"]
    return data


def _make_empty_normalized_data() -> NormalizedClinicalData:
    """Create an empty NormalizedClinicalData (all unknown)."""
    return NormalizedClinicalData(encounter_id=ENCOUNTER_ID)


def _make_conflicting_normalized_data() -> NormalizedClinicalData:
    """Create NormalizedClinicalData with conflicting values."""
    upload_id_1 = uuid4()
    upload_id_2 = uuid4()
    sr1 = _make_source_ref(upload_id_1, "text from source 1")
    sr2 = _make_source_ref(upload_id_2, "text from source 2")

    data = NormalizedClinicalData(encounter_id=ENCOUNTER_ID)

    # Conflicting DOB
    data.patient_demographics.date_of_birth = NormalizedValue(
        status="conflicting",
        values=["01/15/1980", "02/20/1985"],
        selected_value=None,
        source_references=[sr1, sr2],
    )

    # Conflicting diagnosis
    data.diagnoses.append(
        Diagnosis(
            name=NormalizedValue(
                status="conflicting",
                values=["Pneumonia", "Bronchitis"],
                selected_value=None,
                source_references=[sr1, sr2],
            ),
            code=_make_nv("unknown"),
            status="conflicting",
        )
    )

    data.source_references = [f"upload:{upload_id_1}", f"upload:{upload_id_2}"]
    return data


class TestGenerationResultContracts(unittest.TestCase):
    """Tests for the GenerationResult and StructuredDischargeDraft contracts."""

    def test_generation_result_creation(self):
        draft = StructuredDischargeDraft(
            status="draft",
            sections={"test_section": DraftSection(text="test text")},
            global_warnings=["test warning"],
            requires_clinician_review=True,
        )
        result = GenerationResult(
            provider="mock",
            model="mock-v1",
            draft=draft,
            input_artifact_ids=[uuid4()],
        )
        self.assertEqual(result.provider, "mock")
        self.assertEqual(result.model, "mock-v1")
        self.assertEqual(result.draft.status, "draft")
        self.assertTrue(result.draft.requires_clinician_review)
        self.assertEqual(len(result.input_artifact_ids), 1)

    def test_draft_status_is_always_draft(self):
        """StructuredDischargeDraft status must be 'draft', never 'approved'."""
        draft = StructuredDischargeDraft(status="draft", sections={})
        self.assertEqual(draft.status, "draft")
        # Cannot be set to 'approved' — type system prevents it at runtime check
        with self.assertRaises(ValueError):
            StructuredDischargeDraft(status="approved", sections={})  # type: ignore[arg-type]

    def test_draft_section_has_required_fields(self):
        """DraftSection must have text, source_references, missing_information, conflicts."""
        section = DraftSection(
            text="test",
            source_references=["upload:abc"],
            missing_information=["field1"],
            conflicts=["field2"],
        )
        self.assertEqual(section.text, "test")
        self.assertEqual(section.source_references, ["upload:abc"])
        self.assertEqual(section.missing_information, ["field1"])
        self.assertEqual(section.conflicts, ["field2"])


class TestGenerationService(unittest.TestCase):
    """Tests for the GenerationService."""

    def setUp(self):
        self.service = GenerationService()

    def test_complete_normalized_data_produces_all_sections(self):
        """Complete normalized data should produce a draft with all required sections."""
        data = _make_full_normalized_data()
        result = NormalizationResult(
            encounter_id=ENCOUNTER_ID,
            status="success",
            data=data,
            provider="mock",
            model="mock-v1",
        )
        generation_result = self.service.generate(result)

        self.assertIsInstance(generation_result, GenerationResult)
        self.assertEqual(generation_result.provider, "mock")
        self.assertEqual(generation_result.model, "mock-generation-v1")
        self.assertEqual(generation_result.draft.status, "draft")
        self.assertTrue(generation_result.draft.requires_clinician_review)
        self.assertEqual(generation_result.encounter_id if hasattr(generation_result, 'encounter_id') else None, None)  # GenerationResult doesn't have encounter_id directly

        # Check all required sections exist
        draft = generation_result.draft
        required_sections = [
            "patient_and_encounter_details",
            "admission_details",
            "final_diagnosis",
            "clinical_history",
            "examination_findings",
            "investigations",
            "procedures_and_treatment",
            "discharge_medications",
            "follow_up_instructions",
        ]
        for section_key in required_sections:
            self.assertIn(section_key, draft.sections, f"Missing section: {section_key}")
            section = draft.sections[section_key]
            self.assertIsInstance(section, DraftSection)
            self.assertTrue(section.text.strip(), f"Section {section_key} has empty text")

    def test_partial_normalized_data_produces_missing_fields(self):
        """Partial normalized data should produce a draft with missing_information listed."""
        data = _make_empty_normalized_data()
        result = NormalizationResult(
            encounter_id=ENCOUNTER_ID,
            status="empty",
            data=data,
            provider="mock",
        )
        generation_result = self.service.generate(result)

        draft = generation_result.draft
        # All sections should indicate missing information
        for section_key, section in draft.sections.items():
            self.assertTrue(
                section.missing_information or "Not documented" in section.text or "No " in section.text,
                f"Section {section_key} should indicate missing data",
            )

    def test_conflicting_values_remain_unresolved(self):
        """Conflicting values should be documented, not silently resolved."""
        data = _make_conflicting_normalized_data()
        result = NormalizationResult(
            encounter_id=ENCOUNTER_ID,
            status="partial",
            data=data,
            provider="mock",
        )
        generation_result = self.service.generate(result)

        draft = generation_result.draft

        # Patient encounter section should show conflicting DOB
        pe_section = draft.sections["patient_and_encounter_details"]
        self.assertIn("Conflicting values documented", pe_section.text)
        self.assertIn("01/15/1980", pe_section.text)
        self.assertIn("02/20/1985", pe_section.text)
        self.assertIn("date of birth", pe_section.conflicts)

        # Diagnosis section should show conflicting diagnosis
        dx_section = draft.sections["final_diagnosis"]
        self.assertIn("Conflicting values documented", dx_section.text)
        self.assertIn("Pneumonia", dx_section.text)
        self.assertIn("Bronchitis", dx_section.text)
        self.assertIn("final diagnosis name", dx_section.conflicts)

        # Selected values should be None for conflicting fields
        self.assertIsNone(data.patient_demographics.date_of_birth.selected_value)
        self.assertIsNone(data.diagnoses[0].name.selected_value)

    def test_uncertain_diagnosis_is_not_presented_as_final(self):
        data = _make_empty_normalized_data()
        data.diagnoses.append(
            Diagnosis(
                name=NormalizedValue(
                    status="present",
                    values=["Community-acquired pneumonia"],
                    selected_value="Community-acquired pneumonia",
                    negation="uncertain",
                ),
                status="present",
            )
        )
        result = NormalizationResult(
            encounter_id=ENCOUNTER_ID,
            status="partial",
            data=data,
            provider="mock",
        )

        section = self.service.generate(result).draft.sections["final_diagnosis"]

        self.assertIn("Provisional diagnosis (unconfirmed)", section.text)
        self.assertIn("Community-acquired pneumonia", section.text)
        self.assertIn("No confirmed final diagnosis documented.", section.text)
        self.assertIn("final diagnosis", section.missing_information)

    def test_source_reference_preservation(self):
        """Every section with data should preserve source references."""
        data = _make_full_normalized_data()
        result = NormalizationResult(
            encounter_id=ENCOUNTER_ID,
            status="success",
            data=data,
            provider="mock",
        )
        generation_result = self.service.generate(result)

        draft = generation_result.draft
        # Patient encounter section should have source references
        pe_section = draft.sections["patient_and_encounter_details"]
        self.assertGreater(len(pe_section.source_references), 0)
        self.assertTrue(all(ref.startswith("upload:") for ref in pe_section.source_references))

        # Diagnosis section should have source references
        dx_section = draft.sections["final_diagnosis"]
        self.assertGreater(len(dx_section.source_references), 0)

        # input_artifact_ids should include the upload UUIDs
        self.assertGreater(len(generation_result.input_artifact_ids), 0)

    def test_empty_normalization_result(self):
        """Empty normalization result should produce a draft with all sections indicating missing data."""
        data = _make_empty_normalized_data()
        result = NormalizationResult(
            encounter_id=ENCOUNTER_ID,
            status="empty",
            data=data,
            provider="mock",
        )
        generation_result = self.service.generate(result)

        draft = generation_result.draft
        # Draft status should still be "draft"
        self.assertEqual(draft.status, "draft")
        # All sections should exist
        self.assertGreaterEqual(len(draft.sections), 9)
        # No invented values — all should say "Not documented" or similar
        for section in draft.sections.values():
            self.assertTrue(
                "Not documented" in section.text or "No " in section.text or "not documented" in section.text.lower(),
                f"Section should not invent values: {section.text[:100]}",
            )

    def test_no_invented_clinical_values(self):
        """Generation service should never invent clinical values."""
        # Create data with only a patient name — nothing else
        data = NormalizedClinicalData(encounter_id=ENCOUNTER_ID)
        data.patient_demographics.name = _make_nv(
            "present", ["Jane Smith"], "Jane Smith", [_make_source_ref(uuid4())]
        )
        result = NormalizationResult(
            encounter_id=ENCOUNTER_ID,
            status="partial",
            data=data,
            provider="mock",
        )
        generation_result = self.service.generate(result)

        draft = generation_result.draft

        # Patient name section should contain the name
        pe_section = draft.sections["patient_and_encounter_details"]
        self.assertIn("Jane Smith", pe_section.text)

        # Other sections should NOT contain invented values like specific medications, diagnoses, etc.
        med_section = draft.sections["discharge_medications"]
        self.assertNotIn("Amoxicillin", med_section.text)
        self.assertNotIn("Lisinopril", med_section.text)
        self.assertNotIn("metformin", med_section.text.lower())

        dx_section = draft.sections["final_diagnosis"]
        self.assertNotIn("Pneumonia", dx_section.text)
        self.assertNotIn("Diabetes", dx_section.text)

    def test_draft_status_never_approved(self):
        """Generated draft must always have status 'draft', never 'approved'."""
        data = _make_full_normalized_data()
        result = NormalizationResult(
            encounter_id=ENCOUNTER_ID,
            status="success",
            data=data,
            provider="mock",
        )
        generation_result = self.service.generate(result)

        self.assertEqual(generation_result.draft.status, "draft")
        self.assertTrue(generation_result.draft.requires_clinician_review)

    def test_deterministic_output(self):
        """Same input should produce same output."""
        data = _make_full_normalized_data()
        result = NormalizationResult(
            encounter_id=ENCOUNTER_ID,
            status="success",
            data=data,
            provider="mock",
        )
        result1 = self.service.generate(result)
        result2 = self.service.generate(result)

        self.assertEqual(result1.draft.status, result2.draft.status)
        self.assertEqual(
            result1.draft.sections["patient_and_encounter_details"].text,
            result2.draft.sections["patient_and_encounter_details"].text,
        )
        self.assertEqual(
            result1.draft.sections["final_diagnosis"].text,
            result2.draft.sections["final_diagnosis"].text,
        )

    def test_call_count_tracking(self):
        """Service should track call count and last encounter ID."""
        self.assertEqual(self.service.call_count, 0)
        data = _make_full_normalized_data()
        result = NormalizationResult(
            encounter_id=ENCOUNTER_ID,
            status="success",
            data=data,
            provider="mock",
        )
        self.service.generate(result)
        self.assertEqual(self.service.call_count, 1)
        self.assertEqual(self.service.last_encounter_id, ENCOUNTER_ID)

    def test_missing_information_carried_into_draft(self):
        """Missing fields from normalization should appear in draft sections."""
        data = _make_empty_normalized_data()
        result = NormalizationResult(
            encounter_id=ENCOUNTER_ID,
            status="empty",
            data=data,
            provider="mock",
        )
        generation_result = self.service.generate(result)

        draft = generation_result.draft
        # Patient encounter section should list missing fields
        pe_section = draft.sections["patient_and_encounter_details"]
        self.assertTrue(
            len(pe_section.missing_information) > 0,
            f"Should list missing information, got: {pe_section.missing_information}",
        )

    def test_global_warnings_from_normalization(self):
        """Normalization warnings should be carried into the draft's global_warnings."""
        data = _make_full_normalized_data()
        result = NormalizationResult(
            encounter_id=ENCOUNTER_ID,
            status="success",
            data=data,
            provider="mock",
            warnings=["Normalization warning 1", "Normalization warning 2"],
        )
        generation_result = self.service.generate(result)

        self.assertIn("Normalization warning 1", generation_result.draft.global_warnings)
        self.assertIn("Normalization warning 2", generation_result.draft.global_warnings)


class TestGenerationServiceInterfaceIsABC(unittest.TestCase):
    """Tests that GenerationServiceInterface is properly abstract."""

    def test_is_abstract(self):
        self.assertTrue(GenerationServiceInterface.__abstractmethods__)

    def test_cannot_instantiate_directly(self):
        with self.assertRaises(TypeError):
            GenerationServiceInterface()  # type: ignore[abstract]


class TestGenerationEvidencePropagation(unittest.TestCase):
    """Tests that detailed EvidenceReference propagates through generation to DraftSection."""

    def test_evidence_references_propagate_to_draft_section(self):
        """DraftSection.evidence_references should contain detailed evidence
        from NormalizedValue.evidence_references, not just string references."""
        upload_id = uuid4()
        doc_ref = f"upload:{upload_id}#page:1"
        ocr_word_id = uuid4()

        # Create a NormalizedValue with detailed evidence references
        dob_nv = NormalizedValue(
            status="present",
            values=["01/15/1980"],
            selected_value="01/15/1980",
            source_references=[
                SourceReference(source_reference=doc_ref, raw_text="DOB: 01/15/1980")
            ],
            evidence_references=[
                EvidenceReference(
                    evidence_source="ocr",
                    upload_id=upload_id,
                    page_number=1,
                    source_reference=doc_ref,
                    supporting_text="DOB: 01/15/1980",
                    ocr_word_ids=[ocr_word_id],
                    extraction_method="tesseract",
                    confidence_metadata={"average_confidence": 87.5},
                )
            ],
        )
        demo = PatientDemographics()
        demo.date_of_birth = dob_nv
        data = NormalizedClinicalData(
            encounter_id=ENCOUNTER_ID,
            patient_demographics=demo,
        )
        result = NormalizationResult(
            encounter_id=ENCOUNTER_ID,
            status="success",
            data=data,
            provider="mock",
        )
        generation_result = GenerationService().generate(result)

        # Draft section should have detailed evidence references
        encounter_section = generation_result.draft.sections.get("patient_and_encounter_details")
        self.assertIsNotNone(encounter_section)
        self.assertGreaterEqual(len(encounter_section.evidence_references), 1)
        er = encounter_section.evidence_references[0]
        self.assertEqual(er.evidence_source, "ocr")
        self.assertEqual(er.page_number, 1)
        self.assertIn(ocr_word_id, er.ocr_word_ids)
        self.assertEqual(er.confidence_metadata["average_confidence"], 87.5)

    def test_string_source_references_still_populated(self):
        """String source_references should still be populated alongside
        detailed evidence_references for backward compatibility."""
        upload_id = uuid4()
        doc_ref = f"upload:{upload_id}#page:1"
        dob_nv = NormalizedValue(
            status="present",
            values=["01/15/1980"],
            selected_value="01/15/1980",
            source_references=[
                SourceReference(source_reference=doc_ref, raw_text="DOB: 01/15/1980")
            ],
            evidence_references=[
                EvidenceReference(
                    evidence_source="native",
                    source_reference=doc_ref,
                    supporting_text="DOB: 01/15/1980",
                    extraction_method="pypdf",
                    page_number=1,
                )
            ],
        )
        demo = PatientDemographics()
        demo.date_of_birth = dob_nv
        data = NormalizedClinicalData(
            encounter_id=ENCOUNTER_ID,
            patient_demographics=demo,
        )
        result = NormalizationResult(
            encounter_id=ENCOUNTER_ID,
            status="success",
            data=data,
            provider="mock",
        )
        generation_result = GenerationService().generate(result)

        encounter_section = generation_result.draft.sections.get("patient_and_encounter_details")
        self.assertIsNotNone(encounter_section)
        self.assertIn(doc_ref, encounter_section.source_references)
        self.assertGreaterEqual(len(encounter_section.evidence_references), 1)


if __name__ == "__main__":
    unittest.main()
