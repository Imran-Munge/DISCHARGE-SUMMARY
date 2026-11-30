"""Unit tests for clinical draft validation service."""

from __future__ import annotations

import unittest
from uuid import uuid4

from app.services.ai.contracts import DraftSection, GenerationResult, StructuredDischargeDraft
from app.services.ai.generation_service import GenerationService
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
from app.services.ai.validation_contracts import ValidationIssue, ValidationResult, ValidationSeverity
from app.services.ai.validation_service import ValidationService, ValidationServiceInterface

ENCOUNTER_ID = uuid4()
UPLOAD_ID = uuid4()


def _make_source_ref(upload_id: uuid4 = UPLOAD_ID, raw_text: str = "source text") -> SourceReference:
    return SourceReference(source_reference=f"upload:{upload_id}", raw_text=raw_text)


def _make_nv(
    status: FindingStatus = "present",
    values: list[str] | None = None,
    selected_value: str | None = None,
    source_refs: list[SourceReference] | None = None,
) -> NormalizedValue:
    if values is None:
        values = []
    if selected_value is not None and selected_value not in values:
        values = [selected_value]
    if source_refs is None:
        source_refs = [_make_source_ref()]
    return NormalizedValue(
        status=status,
        values=values,
        selected_value=selected_value,
        source_references=source_refs,
    )


def _make_complete_normalized_data() -> NormalizedClinicalData:
    """Create fully populated normalized data."""
    data = NormalizedClinicalData(encounter_id=ENCOUNTER_ID)

    sr = _make_source_ref()

    # Patient demographics
    data.patient_demographics.name = _make_nv("present", ["John Doe"], "John Doe", [sr])
    data.patient_demographics.date_of_birth = _make_nv("present", ["01/15/1980"], "01/15/1980", [sr])
    data.patient_demographics.gender = _make_nv("present", ["male"], "male", [sr])
    data.patient_demographics.medical_record_number = _make_nv("present", ["MRN-12345"], "MRN-12345", [sr])
    data.patient_demographics.age = _make_nv("present", ["45 years"], "45 years", [sr])
    data.patient_demographics.ipd_number = _make_nv("present", ["IPD-2024-001"], "IPD-2024-001", [sr])

    # Encounter dates
    data.encounter_dates.admission_date = _make_nv("present", ["03/10/2026"], "03/10/2026", [sr])
    data.encounter_dates.discharge_date = _make_nv("present", ["03/15/2026"], "03/15/2026", [sr])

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
            dosage=_make_nv("present", ["1 tablet"], "1 tablet", [sr]),
            route=_make_nv("present", ["oral"], "oral", [sr]),
            frequency=_make_nv("present", ["twice daily"], "twice daily", [sr]),
            status="present",
        )
    )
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

    data.source_references = [f"upload:{UPLOAD_ID}"]
    return data


def _make_empty_normalized_data() -> NormalizedClinicalData:
    return NormalizedClinicalData(encounter_id=ENCOUNTER_ID)


def _make_complete_draft() -> StructuredDischargeDraft:
    """Create a draft with all sections populated and source references."""
    sr = f"upload:{UPLOAD_ID}"
    sections = {}
    for key in [
        "patient_and_encounter_details",
        "admission_details",
        "final_diagnosis",
        "clinical_history",
        "examination_findings",
        "investigations",
        "procedures_and_treatment",
        "discharge_medications",
        "follow_up_instructions",
    ]:
        sections[key] = DraftSection(
            text=f"Content for {key}",
            source_references=[sr],
            missing_information=[],
            conflicts=[],
        )
    return StructuredDischargeDraft(
        status="draft",
        sections=sections,
        global_warnings=[],
        requires_clinician_review=True,
    )


class TestValidationContracts(unittest.TestCase):
    """Tests for validation data contracts."""

    def test_validation_issue_creation(self):
        issue = ValidationIssue(
            severity="error",
            field="patient_demographics.name",
            description="Patient name is missing",
            source_references=["upload:abc"],
            section="patient_and_encounter_details",
        )
        self.assertEqual(issue.severity, "error")
        self.assertEqual(issue.field, "patient_demographics.name")
        self.assertEqual(issue.source_references, ["upload:abc"])

    def test_validation_result_creation(self):
        result = ValidationResult(
            encounter_id=ENCOUNTER_ID,
            status="valid",
            issues=[],
            summary="All clear",
            can_proceed_to_review=True,
        )
        self.assertEqual(result.status, "valid")
        self.assertTrue(result.can_proceed_to_review)

    def test_validation_severity_levels(self):
        for sev in ["info", "warning", "error", "critical"]:
            issue = ValidationIssue(severity=sev, field="test.field", description="test")
            self.assertEqual(issue.severity, sev)


class TestValidationService(unittest.TestCase):
    """Tests for the ValidationService."""

    def setUp(self):
        self.service = ValidationService()
        self.generation_service = GenerationService()

    def test_valid_complete_draft(self):
        """A complete draft with all required fields should validate as 'valid'."""
        norm_data = _make_complete_normalized_data()
        norm_result = NormalizationResult(
            encounter_id=ENCOUNTER_ID,
            status="success",
            data=norm_data,
            provider="mock",
        )
        gen_result = self.generation_service.generate(norm_result)

        validation_result = self.service.validate(norm_result, gen_result)

        self.assertIsInstance(validation_result, ValidationResult)
        self.assertEqual(validation_result.encounter_id, ENCOUNTER_ID)
        self.assertEqual(validation_result.status, "valid")
        self.assertTrue(validation_result.can_proceed_to_review)
        self.assertEqual(len(validation_result.issues), 0)

    def test_missing_required_patient_fields(self):
        """Missing patient name, DOB, or MRN should produce critical issues."""
        data = _make_empty_normalized_data()
        result = NormalizationResult(
            encounter_id=ENCOUNTER_ID,
            status="empty",
            data=data,
            provider="mock",
        )
        gen_result = self.generation_service.generate(result)

        validation_result = self.service.validate(result, gen_result)

        self.assertEqual(validation_result.status, "critical")
        self.assertFalse(validation_result.can_proceed_to_review)

        critical_issues = [i for i in validation_result.issues if i.severity == "critical"]
        self.assertGreaterEqual(len(critical_issues), 3)  # name, DOB, MRN

        patient_name_issues = [i for i in critical_issues if i.field == "patient_demographics.name"]
        self.assertEqual(len(patient_name_issues), 1)

    def test_missing_required_encounter_fields(self):
        """Missing admission or discharge date should produce critical issues."""
        data = _make_empty_normalized_data()
        result = NormalizationResult(
            encounter_id=ENCOUNTER_ID,
            status="empty",
            data=data,
            provider="mock",
        )
        gen_result = self.generation_service.generate(result)

        validation_result = self.service.validate(result, gen_result)

        encounter_issues = [i for i in validation_result.issues if "encounter_dates" in i.field]
        self.assertGreaterEqual(len(encounter_issues), 2)  # admission + discharge

    def test_conflicting_diagnoses(self):
        """Conflicting diagnosis values should produce an error."""
        data = _make_complete_normalized_data()
        # Make diagnosis conflicting
        data.diagnoses[0].name = NormalizedValue(
            status="conflicting",
            values=["Pneumonia", "Bronchitis"],
            selected_value=None,
            source_references=[_make_source_ref(), _make_source_ref()],
        )
        result = NormalizationResult(
            encounter_id=ENCOUNTER_ID,
            status="partial",
            data=data,
            provider="mock",
        )
        gen_result = self.generation_service.generate(result)

        validation_result = self.service.validate(result, gen_result)

        error_issues = [i for i in validation_result.issues if i.severity == "error"]
        self.assertGreaterEqual(len(error_issues), 1)
        diagnosis_issues = [i for i in error_issues if "final_diagnosis" in i.field]
        self.assertEqual(len(diagnosis_issues), 1)

    def test_missing_medication_details(self):
        """Missing medication dosage, route, or frequency should produce warnings."""
        data = _make_complete_normalized_data()
        # Make medication missing dosage
        data.medications[0].dosage = _make_nv("unknown")
        result = NormalizationResult(
            encounter_id=ENCOUNTER_ID,
            status="partial",
            data=data,
            provider="mock",
        )
        gen_result = self.generation_service.generate(result)

        validation_result = self.service.validate(result, gen_result)

        warning_issues = [i for i in validation_result.issues if i.severity == "warning"]
        med_issues = [i for i in warning_issues if "dosage" in i.field]
        self.assertEqual(len(med_issues), 1)

    def test_provisional_diagnosis_does_not_satisfy_final_diagnosis_requirement(self):
        data = _make_complete_normalized_data()
        data.diagnoses[0].name.negation = "uncertain"
        result = NormalizationResult(
            encounter_id=ENCOUNTER_ID,
            status="partial",
            data=data,
            provider="mock",
        )
        gen_result = self.generation_service.generate(result)

        validation_result = self.service.validate(result, gen_result)

        self.assertFalse(validation_result.can_proceed_to_review)
        self.assertTrue(
            any(
                issue.field == "final_diagnosis" and issue.severity == "error"
                for issue in validation_result.issues
            )
        )

    def test_missing_allergy_information_is_info_not_error(self):
        """Missing allergy info should be info-level, NOT interpreted as 'no known allergies'."""
        data = _make_complete_normalized_data()
        data.allergies = []  # No allergies documented
        result = NormalizationResult(
            encounter_id=ENCOUNTER_ID,
            status="success",
            data=data,
            provider="mock",
        )
        gen_result = self.generation_service.generate(result)

        validation_result = self.service.validate(result, gen_result)

        info_issues = [i for i in validation_result.issues if i.severity == "info"]
        allergy_issues = [i for i in info_issues if "allergies" in i.field]
        self.assertEqual(len(allergy_issues), 1)
        # The description must NOT say "no known allergies"
        desc = allergy_issues[0].description.lower()
        self.assertNotIn("no known allergies", desc)
        self.assertIn("absence of documentation", desc)

    def test_invalid_date_ordering(self):
        """Discharge date before admission date should produce an error."""
        data = _make_complete_normalized_data()
        data.encounter_dates.admission_date = _make_nv("present", ["03/15/2026"], "03/15/2026")
        data.encounter_dates.discharge_date = _make_nv("present", ["03/10/2026"], "03/10/2026")
        result = NormalizationResult(
            encounter_id=ENCOUNTER_ID,
            status="success",
            data=data,
            provider="mock",
        )
        gen_result = self.generation_service.generate(result)

        validation_result = self.service.validate(result, gen_result)

        error_issues = [i for i in validation_result.issues if i.severity == "error"]
        date_issues = [i for i in error_issues if "discharge_date" in i.field or "admission_date" in i.field]
        self.assertGreaterEqual(len(date_issues), 1)

    def test_written_month_date_ordering(self):
        data = _make_complete_normalized_data()
        data.encounter_dates.admission_date = _make_nv(
            "present",
            ["03 November 2026"],
            "03 November 2026",
        )
        data.encounter_dates.discharge_date = _make_nv(
            "present",
            ["07 November 2026"],
            "07 November 2026",
        )
        result = NormalizationResult(
            encounter_id=ENCOUNTER_ID,
            status="success",
            data=data,
            provider="mock",
        )
        gen_result = self.generation_service.generate(result)

        validation_result = self.service.validate(result, gen_result)

        self.assertFalse(
            any(
                "Date ordering is invalid" in issue.description
                for issue in validation_result.issues
            )
        )

        data.encounter_dates.admission_date = _make_nv(
            "present",
            ["07 November 2026"],
            "07 November 2026",
        )
        data.encounter_dates.discharge_date = _make_nv(
            "present",
            ["03 November 2026"],
            "03 November 2026",
        )
        reversed_result = NormalizationResult(
            encounter_id=ENCOUNTER_ID,
            status="success",
            data=data,
            provider="mock",
        )
        reversed_generation = self.generation_service.generate(reversed_result)

        reversed_validation = self.service.validate(
            reversed_result, reversed_generation
        )

        self.assertTrue(
            any(
                "Date ordering is invalid" in issue.description
                for issue in reversed_validation.issues
            )
        )

    def test_missing_investigation_units(self):
        """Investigations missing units should produce warnings."""
        data = _make_complete_normalized_data()
        data.investigations[0].unit = _make_nv("unknown")
        result = NormalizationResult(
            encounter_id=ENCOUNTER_ID,
            status="partial",
            data=data,
            provider="mock",
        )
        gen_result = self.generation_service.generate(result)

        validation_result = self.service.validate(result, gen_result)

        warning_issues = [i for i in validation_result.issues if i.severity == "warning"]
        unit_issues = [i for i in warning_issues if "unit" in i.field]
        self.assertEqual(len(unit_issues), 1)

    def test_imaging_results_do_not_require_measurement_units(self):
        """Imaging descriptions are not numeric measurements with units."""
        data = _make_complete_normalized_data()
        data.investigations[0].name = _make_nv(selected_value="Chest X-ray")
        data.investigations[0].result = _make_nv(
            selected_value="Patchy lower-zone opacity"
        )
        data.investigations[0].unit = _make_nv(status="unknown")
        result = NormalizationResult(
            encounter_id=ENCOUNTER_ID,
            status="partial",
            data=data,
            provider="mock",
        )
        generation = self.generation_service.generate(result)

        validation = self.service.validate(result, generation)

        self.assertFalse(
            any(issue.field == "investigations.unit" for issue in validation.issues)
        )

    def test_draft_without_source_references(self):
        """Draft sections with content but no source references should produce warnings."""
        norm_data = _make_complete_normalized_data()
        norm_result = NormalizationResult(
            encounter_id=ENCOUNTER_ID,
            status="success",
            data=norm_data,
            provider="mock",
        )

        # Create draft with a section that has content but no source refs
        sections = {}
        for key in [
            "patient_and_encounter_details",
            "admission_details",
            "final_diagnosis",
            "clinical_history",
            "examination_findings",
            "investigations",
            "procedures_and_treatment",
            "discharge_medications",
            "follow_up_instructions",
        ]:
            sections[key] = DraftSection(
                text=f"Content for {key}",
                source_references=[],  # No source references!
                missing_information=[],
                conflicts=[],
            )
        draft = StructuredDischargeDraft(
            status="draft",
            sections=sections,
            global_warnings=[],
            requires_clinician_review=True,
        )
        gen_result = GenerationResult(
            provider="mock",
            model="mock-v1",
            draft=draft,
            input_artifact_ids=[],
        )

        validation_result = self.service.validate(norm_result, gen_result)

        warning_issues = [i for i in validation_result.issues if i.severity == "warning"]
        ref_issues = [i for i in warning_issues if "source reference" in i.description.lower()]
        self.assertGreaterEqual(len(ref_issues), 1)

    def test_unresolved_missing_info_in_draft(self):
        """Draft sections with missing_information should produce warnings."""
        norm_data = _make_complete_normalized_data()
        norm_result = NormalizationResult(
            encounter_id=ENCOUNTER_ID,
            status="success",
            data=norm_data,
            provider="mock",
        )

        sections = {}
        for key in [
            "patient_and_encounter_details",
            "admission_details",
            "final_diagnosis",
            "clinical_history",
            "examination_findings",
            "investigations",
            "procedures_and_treatment",
            "discharge_medications",
            "follow_up_instructions",
        ]:
            sections[key] = DraftSection(
                text=f"Content for {key}",
                source_references=[f"upload:{UPLOAD_ID}"],
                missing_information=["some missing field"],
                conflicts=[],
            )
        draft = StructuredDischargeDraft(
            status="draft",
            sections=sections,
            global_warnings=[],
            requires_clinician_review=True,
        )
        gen_result = GenerationResult(
            provider="mock",
            model="mock-v1",
            draft=draft,
            input_artifact_ids=[],
        )

        validation_result = self.service.validate(norm_result, gen_result)

        warning_issues = [i for i in validation_result.issues if i.severity == "warning"]
        missing_issues = [i for i in warning_issues if "missing information" in i.description.lower()]
        self.assertGreaterEqual(len(missing_issues), 1)

    def test_empty_draft(self):
        """An empty draft should validate but with missing field issues."""
        data = _make_empty_normalized_data()
        result = NormalizationResult(
            encounter_id=ENCOUNTER_ID,
            status="empty",
            data=data,
            provider="mock",
        )
        gen_result = self.generation_service.generate(result)

        validation_result = self.service.validate(result, gen_result)

        # Empty draft should have issues but not crash
        self.assertIsInstance(validation_result, ValidationResult)
        self.assertIn(validation_result.status, ("critical", "errors", "warnings"))

    def test_multiple_severity_levels(self):
        """A draft can have issues at multiple severity levels simultaneously."""
        data = _make_complete_normalized_data()
        # Remove patient name (critical)
        data.patient_demographics.name = _make_nv("unknown")
        # Make diagnosis conflicting (error)
        data.diagnoses[0].name = NormalizedValue(
            status="conflicting",
            values=["Pneumonia", "Bronchitis"],
            selected_value=None,
            source_references=[_make_source_ref(), _make_source_ref()],
        )
        # Make medication missing dosage (warning)
        data.medications[0].dosage = _make_nv("unknown")
        # No allergies (info)
        data.allergies = []

        result = NormalizationResult(
            encounter_id=ENCOUNTER_ID,
            status="partial",
            data=data,
            provider="mock",
        )
        gen_result = self.generation_service.generate(result)

        validation_result = self.service.validate(result, gen_result)

        severities = {i.severity for i in validation_result.issues}
        self.assertIn("critical", severities)
        self.assertIn("error", severities)
        self.assertIn("warning", severities)
        self.assertIn("info", severities)
        self.assertEqual(validation_result.status, "critical")
        self.assertFalse(validation_result.can_proceed_to_review)

    def test_critical_summary_reports_severity_breakdown(self):
        issues = [
            ValidationIssue(
                severity="critical",
                field="required",
                description="Missing required information",
            )
            for _ in range(5)
        ] + [
            ValidationIssue(
                severity="warning",
                field="review",
                description="Clinician review needed",
            )
            for _ in range(96)
        ]

        summary = self.service._build_summary("critical", issues)

        self.assertIn("101 issue(s)", summary)
        self.assertIn("5 critical issue(s)", summary)
        self.assertIn("96 warning(s)", summary)
        self.assertNotIn("101 critical", summary)

    def test_source_reference_preservation(self):
        """Validation issues should preserve source references where available."""
        data = _make_complete_normalized_data()
        data.patient_demographics.name = _make_nv("unknown")
        result = NormalizationResult(
            encounter_id=ENCOUNTER_ID,
            status="partial",
            data=data,
            provider="mock",
        )
        gen_result = self.generation_service.generate(result)

        validation_result = self.service.validate(result, gen_result)

        name_issues = [i for i in validation_result.issues if i.field == "patient_demographics.name"]
        self.assertEqual(len(name_issues), 1)
        self.assertGreater(len(name_issues[0].source_references), 0)

    def test_validation_interface_is_abc(self):
        """ValidationServiceInterface should be abstract."""
        self.assertTrue(ValidationServiceInterface.__abstractmethods__)

    def test_cannot_instantiate_interface_directly(self):
        with self.assertRaises(TypeError):
            ValidationServiceInterface()  # type: ignore[abstract]

    def test_validation_service_attributes(self):
        """ValidationService should have provider and model attributes."""
        self.assertEqual(self.service.PROVIDER_NAME, "mock")
        self.assertEqual(self.service.MODEL_NAME, "mock-validation-v1")


class TestValidationResultStatuses(unittest.TestCase):
    """Tests for validation result status transitions."""

    def setUp(self):
        self.service = ValidationService()

    def test_info_only_status(self):
        """Only info-level issues should produce 'info_only' status."""
        data = _make_complete_normalized_data()
        # Add an info issue manually via missing allergies
        data.allergies = []
        result = NormalizationResult(
            encounter_id=ENCOUNTER_ID,
            status="success",
            data=data,
            provider="mock",
        )
        gen_result = self._generate(result)

        validation_result = self.service.validate(result, gen_result)

        # Should be at most 'info_only' since no errors/critical
        self.assertNotEqual(validation_result.status, "critical")
        self.assertNotEqual(validation_result.status, "errors")

    def _generate(self, norm_result: NormalizationResult) -> GenerationResult:
        return GenerationService().generate(norm_result)


class TestProviderEvidenceValidation(unittest.TestCase):
    """Tests that provider-sourced evidence is flagged as not verified."""

    def setUp(self):
        self.service = ValidationService()

    def test_provider_evidence_triggers_warning(self):
        """AI-provider-derived evidence should trigger a validation warning,
        not be silently accepted as verified."""
        upload_id = uuid4()
        doc_ref = f"upload:{upload_id}#page:1"
        # Create a NormalizedValue with provider-sourced evidence
        dob_nv = NormalizedValue(
            status="present",
            values=["01/15/1980"],
            selected_value="01/15/1980",
            source_references=[
                SourceReference(source_reference=doc_ref, raw_text="DOB: 01/15/1980")
            ],
            evidence_references=[
                EvidenceReference(
                    evidence_source="provider",
                    source_reference=doc_ref,
                    supporting_text="DOB: 01/15/1980 (AI-suggested)",
                    extraction_method="llm",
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
        gen_result = GenerationService().generate(result)

        validation_result = self.service.validate(result, gen_result)

        # Should find a warning about provider-sourced evidence
        provider_warnings = [
            i for i in validation_result.issues
            if "provider-derived" in i.description or "AI-provider-derived" in i.description
        ]
        self.assertGreaterEqual(len(provider_warnings), 1)
        self.assertEqual(provider_warnings[0].severity, "warning")

    def test_native_evidence_no_provider_warning(self):
        """Native-sourced evidence should NOT trigger a provider warning."""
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
        gen_result = GenerationService().generate(result)

        validation_result = self.service.validate(result, gen_result)

        # Should NOT find provider-derived warnings
        provider_warnings = [
            i for i in validation_result.issues
            if "provider-derived" in i.description or "AI-provider-derived" in i.description
        ]
        self.assertEqual(len(provider_warnings), 0)

    def test_provider_evidence_not_verified(self):
        """Provider content cannot silently become verified source evidence -
        it always requires clinician confirmation."""
        upload_id = uuid4()
        doc_ref = f"upload:{upload_id}#page:1"
        diagnosis_nv = NormalizedValue(
            status="present",
            values=["Pneumonia"],
            selected_value="Pneumonia",
            source_references=[
                SourceReference(source_reference=doc_ref, raw_text="Diagnosis: Pneumonia (AI-suggested)")
            ],
            evidence_references=[
                EvidenceReference(
                    evidence_source="provider",
                    source_reference=doc_ref,
                    supporting_text="Diagnosis: Pneumonia (AI-suggested)",
                    extraction_method="llm",
                    page_number=1,
                )
            ],
        )
        dx = Diagnosis(name=diagnosis_nv, code=NormalizedValue(status="unknown"), status="present")
        data = NormalizedClinicalData(
            encounter_id=ENCOUNTER_ID,
            diagnoses=[dx],
        )
        result = NormalizationResult(
            encounter_id=ENCOUNTER_ID,
            status="success",
            data=data,
            provider="mock",
        )
        gen_result = GenerationService().generate(result)

        validation_result = self.service.validate(result, gen_result)

        provider_warnings = [
            i for i in validation_result.issues
            if "provider-derived" in i.description or "AI-provider-derived" in i.description
        ]
        self.assertGreaterEqual(len(provider_warnings), 1)
        self.assertEqual(provider_warnings[0].severity, "warning")


if __name__ == "__main__":
    unittest.main()
