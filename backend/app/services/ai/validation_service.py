from __future__ import annotations

from abc import ABC, abstractmethod
from collections import Counter
from datetime import date, datetime
import re
from typing import Literal
from uuid import UUID

from app.services.ai.contracts import DraftSection, GenerationResult, StructuredDischargeDraft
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
from app.services.ai.validation_contracts import (
    REQUIRED_CLINICAL_FIELDS,
    REQUIRED_ENCOUNTER_FIELDS,
    REQUIRED_INVESTIGATION_SUBFIELDS,
    REQUIRED_MEDICATION_SUBFIELDS,
    REQUIRED_PATIENT_FIELDS,
    ValidationIssue,
    ValidationResult,
    ValidationSeverity,
)
from app.services.ai.section_keys import (
    ADMISSION_DETAILS,
    CLINICAL_HISTORY,
    DISCHARGE_MEDICATIONS,
    EXAMINATION_FINDINGS,
    FINAL_DIAGNOSIS,
    FOLLOW_UP_INSTRUCTIONS,
    INVESTIGATIONS,
    PATIENT_AND_ENCOUNTER_DETAILS,
    PROCEDURES_AND_TREATMENT,
)


class ValidationServiceInterface(ABC):
    """Abstract interface for clinical draft validation.

    Implementations validate NormalizationResult and GenerationResult
    before a draft can proceed to clinician review. Keep independent
    of any AI provider and frontend.
    """

    @abstractmethod
    def validate(
        self,
        normalization_result: NormalizationResult,
        generation_result: GenerationResult,
    ) -> ValidationResult:
        """Validate normalized clinical data and generated draft.

        Args:
            normalization_result: Result from the normalization service.
            generation_result: Result from the generation service.

        Returns:
            ValidationResult with issues classified by severity and an
            overall status indicating whether the draft can proceed.
        """
        raise NotImplementedError


class ValidationService(ValidationServiceInterface):
    """Deterministic validation service for clinical drafts.

    Validates normalized clinical data and generated draft sections,
    detecting missing required fields, conflicting findings, missing
    medication details, invalid date ordering, and unsupported draft
    statements. Never invents values or selects between conflicting
    clinical findings.
    """

    PROVIDER_NAME = "mock"
    MODEL_NAME = "mock-validation-v1"

    # Section keys matching GenerationService
    SECTION_PATIENT_ENCOUNTER = PATIENT_AND_ENCOUNTER_DETAILS
    SECTION_ADMISSION = ADMISSION_DETAILS
    SECTION_DIAGNOSIS = FINAL_DIAGNOSIS
    SECTION_HISTORY = CLINICAL_HISTORY
    SECTION_EXAMINATION = EXAMINATION_FINDINGS
    SECTION_INVESTIGATIONS = INVESTIGATIONS
    SECTION_PROCEDURES = PROCEDURES_AND_TREATMENT
    SECTION_MEDICATIONS = DISCHARGE_MEDICATIONS
    SECTION_FOLLOW_UP = FOLLOW_UP_INSTRUCTIONS

    def validate(
        self,
        normalization_result: NormalizationResult,
        generation_result: GenerationResult,
    ) -> ValidationResult:
        """Validate normalized clinical data and generated draft.

        Args:
            normalization_result: Result from the normalization service.
            generation_result: Result from the generation service.

        Returns:
            ValidationResult with issues classified by severity.
        """
        data: NormalizedClinicalData = normalization_result.data
        draft: StructuredDischargeDraft = generation_result.draft

        issues: list[ValidationIssue] = []

        # ------------------------------------------------------------------
        # 1. Required patient fields
        # ------------------------------------------------------------------
        for field_key, rationale in REQUIRED_PATIENT_FIELDS:
            self._check_required_patient_field(data, field_key, rationale, issues)

        # ------------------------------------------------------------------
        # 2. Required encounter fields
        # ------------------------------------------------------------------
        for field_key, rationale in REQUIRED_ENCOUNTER_FIELDS:
            self._check_required_encounter_field(data, field_key, rationale, issues)

        # ------------------------------------------------------------------
        # 3. Required clinical fields (final diagnosis)
        # ------------------------------------------------------------------
        for field_key, rationale in REQUIRED_CLINICAL_FIELDS:
            self._check_required_clinical_field(data, field_key, rationale, issues)

        # ------------------------------------------------------------------
        # 4. Date ordering: admission must be <= discharge
        # ------------------------------------------------------------------
        self._check_date_ordering(data, issues)

        # ------------------------------------------------------------------
        # 5. Conflicting diagnoses
        # ------------------------------------------------------------------
        self._check_conflicting_diagnoses(data, issues)

        # ------------------------------------------------------------------
        # 6. Conflicting clinical findings (examination, investigations, etc.)
        # ------------------------------------------------------------------
        self._check_conflicting_findings(data, issues)

        # ------------------------------------------------------------------
        # 7. Medication sub-fields (dosage, route, frequency)
        # ------------------------------------------------------------------
        self._check_medication_subfields(data, issues)

        # ------------------------------------------------------------------
        # 8. Allergy information (missing allergy info is info-only,
        #    NOT interpreted as "no known allergies")
        # ------------------------------------------------------------------
        self._check_allergy_information(data, issues)

        # ------------------------------------------------------------------
        # 9. Investigation units
        # ------------------------------------------------------------------
        self._check_investigation_units(data, issues)

        # ------------------------------------------------------------------
        # 10. Draft sections without source references
        # ------------------------------------------------------------------
        self._check_draft_source_references(draft, issues)

        # ------------------------------------------------------------------
        # 11. Unresolved missing-information fields in draft sections
        # ------------------------------------------------------------------
        self._check_unresolved_missing_info(draft, issues)

        # ------------------------------------------------------------------
        # 12. Provider-sourced evidence is not independently verified
        # ------------------------------------------------------------------
        self._check_provider_evidence_not_verified(data, draft, issues)

        # ------------------------------------------------------------------
        # 13. Negated clinical values should not be treated as present
        # ------------------------------------------------------------------
        self._check_negated_values_not_treated_as_present(data, draft, issues)

        # ------------------------------------------------------------------
        # 14. Historical conditions should not be treated as current
        # ------------------------------------------------------------------
        self._check_historical_conditions_not_treated_as_current(data, draft, issues)

        # ------------------------------------------------------------------
        # Determine overall status
        # ------------------------------------------------------------------
        status, can_proceed = self._determine_status(issues)

        summary = self._build_summary(status, issues)

        return ValidationResult(
            encounter_id=normalization_result.encounter_id,
            status=status,
            issues=issues,
            summary=summary,
            can_proceed_to_review=can_proceed,
        )

    # ------------------------------------------------------------------
    # Private validation helpers
    # ------------------------------------------------------------------

    def _check_required_patient_field(
        self,
        data: NormalizedClinicalData,
        field_key: str,
        rationale: str,
        issues: list[ValidationIssue],
    ) -> None:
        """Check a required patient demographic field."""
        demo = data.patient_demographics
        field_map = {
            "patient_demographics.name": demo.name,
            "patient_demographics.date_of_birth": demo.date_of_birth,
            "patient_demographics.age": demo.age,
            "patient_demographics.medical_record_number": demo.medical_record_number,
            "patient_demographics.ipd_number": demo.ipd_number,
        }
        nv = field_map.get(field_key)
        if nv is None:
            return
        if nv.status in ("unknown", "conflicting"):
            source_refs = [sr.source_reference for sr in nv.source_references]
            issues.append(
                ValidationIssue(
                    severity="critical",
                    field=field_key,
                    description=f"Required patient field missing or conflicting: {rationale}",
                    source_references=source_refs,
                    section=self.SECTION_PATIENT_ENCOUNTER,
                )
            )

    def _check_required_encounter_field(
        self,
        data: NormalizedClinicalData,
        field_key: str,
        rationale: str,
        issues: list[ValidationIssue],
    ) -> None:
        """Check a required encounter field."""
        dates = data.encounter_dates
        field_map = {
            "encounter_dates.admission_date": dates.admission_date,
            "encounter_dates.discharge_date": dates.discharge_date,
        }
        nv = field_map.get(field_key)
        if nv is None:
            return
        if nv.status in ("unknown", "conflicting"):
            source_refs = [sr.source_reference for sr in nv.source_references]
            issues.append(
                ValidationIssue(
                    severity="critical",
                    field=field_key,
                    description=f"Required encounter field missing or conflicting: {rationale}",
                    source_references=source_refs,
                    section=self.SECTION_ADMISSION,
                )
            )

    def _check_required_clinical_field(
        self,
        data: NormalizedClinicalData,
        field_key: str,
        rationale: str,
        issues: list[ValidationIssue],
    ) -> None:
        """Check a required clinical field."""
        if field_key == "final_diagnosis":
            has_confirmed_diagnosis = any(
                dx.name.status != "unknown"
                and dx.name.negation not in ("uncertain", "negated")
                for dx in data.diagnoses
            )
            if not has_confirmed_diagnosis:
                issues.append(
                    ValidationIssue(
                        severity="error",
                        field=field_key,
                        description=(
                            "No confirmed final diagnosis is documented. "
                            f"{rationale}"
                        ),
                        section=self.SECTION_DIAGNOSIS,
                    )
                )
            for dx in data.diagnoses:
                if dx.name.status == "unknown":
                    source_refs = [sr.source_reference for sr in dx.name.source_references]
                    issues.append(
                        ValidationIssue(
                            severity="error",
                            field=field_key,
                            description=f"Diagnosis name missing or conflicting: {rationale}",
                            source_references=source_refs,
                            section=self.SECTION_DIAGNOSIS,
                        )
                    )

    def _check_date_ordering(
        self, data: NormalizedClinicalData, issues: list[ValidationIssue]
    ) -> None:
        """Check that admission date is not after discharge date."""
        adm = data.encounter_dates.admission_date
        disc = data.encounter_dates.discharge_date

        if adm.status != "present" or disc.status != "present":
            return  # Cannot compare if either is missing

        adm_val = adm.selected_value
        disc_val = disc.selected_value
        if not adm_val or not disc_val:
            return

        try:
            adm_date = self._parse_date(adm_val)
            disc_date = self._parse_date(disc_val)
        except ValueError:
            return  # Cannot parse, skip ordering check

        if disc_date < adm_date:
            source_refs = [sr.source_reference for sr in disc.source_references]
            source_refs.extend(sr.source_reference for sr in adm.source_references)
            issues.append(
                ValidationIssue(
                    severity="error",
                    field="encounter_dates.discharge_date",
                    description=(
                        f"Discharge date ({disc_val}) is before admission date ({adm_val}). "
                        "Date ordering is invalid."
                    ),
                    source_references=sorted(set(source_refs)),
                    section=self.SECTION_ADMISSION,
                )
            )

    @staticmethod
    def _parse_date(value: str) -> date:
        """Parse a date string in common formats."""
        match = re.match(
            r"^\s*(\d{1,2}[/-]\d{1,2}[/-]\d{4}|\d{4}-\d{2}-\d{2}|"
            r"\d{1,2}\s+[A-Za-z]+\s+\d{4})\b",
            value,
        )
        date_text = match.group(1) if match else value.strip()
        for fmt in (
            "%m/%d/%Y",
            "%m-%d-%Y",
            "%Y-%m-%d",
            "%d/%m/%Y",
            "%d-%m-%Y",
            "%d %B %Y",
            "%d %b %Y",
        ):
            try:
                return datetime.strptime(date_text, fmt).date()
            except ValueError:
                continue
        raise ValueError(f"Cannot parse date: {value}")

    def _check_conflicting_diagnoses(
        self, data: NormalizedClinicalData, issues: list[ValidationIssue]
    ) -> None:
        """Check for conflicting diagnosis names across sources."""
        for dx in data.diagnoses:
            if dx.name.status == "conflicting":
                source_refs = [sr.source_reference for sr in dx.name.source_references]
                issues.append(
                    ValidationIssue(
                        severity="error",
                        field="final_diagnosis",
                        description=(
                            f"Conflicting diagnosis values documented: "
                            f"{'; '.join(dx.name.values)}. "
                            "No single value selected; clinician review required."
                        ),
                        source_references=source_refs,
                        section=self.SECTION_DIAGNOSIS,
                    )
                )

    def _check_conflicting_findings(
        self, data: NormalizedClinicalData, issues: list[ValidationIssue]
    ) -> None:
        """Check for conflicting clinical findings across all finding types."""
        # Examination findings
        for finding in data.examination_findings:
            if finding.finding.status == "conflicting":
                source_refs = [sr.source_reference for sr in finding.finding.source_references]
                issues.append(
                    ValidationIssue(
                        severity="error",
                        field="examination_findings.system",
                        description=(
                            f"Conflicting {finding.system} examination findings: "
                            f"{'; '.join(finding.finding.values)}. "
                            "Clinician review required."
                        ),
                        source_references=source_refs,
                        section=self.SECTION_EXAMINATION,
                    )
                )

        # Investigations
        for inv in data.investigations:
            if inv.result.status == "conflicting":
                source_refs = [sr.source_reference for sr in inv.result.source_references]
                issues.append(
                    ValidationIssue(
                        severity="error",
                        field="investigations.name",
                        description=(
                            f"Conflicting investigation results for {inv.name.selected_value or 'unknown'}: "
                            f"{'; '.join(inv.result.values)}."
                        ),
                        source_references=source_refs,
                        section=self.SECTION_INVESTIGATIONS,
                    )
                )

        # Medications
        for med in data.medications:
            if med.name.status == "conflicting":
                source_refs = [sr.source_reference for sr in med.name.source_references]
                issues.append(
                    ValidationIssue(
                        severity="error",
                        field="discharge_medications",
                        description=(
                            f"Conflicting medication names: {'; '.join(med.name.values)}."
                        ),
                        source_references=source_refs,
                        section=self.SECTION_MEDICATIONS,
                    )
                )

        # Allergies
        for allergy in data.allergies:
            if allergy.allergen.status == "conflicting":
                source_refs = [sr.source_reference for sr in allergy.allergen.source_references]
                issues.append(
                    ValidationIssue(
                        severity="error",
                        field="allergies",
                        description=(
                            f"Conflicting allergy allergens: {'; '.join(allergy.allergen.values)}."
                        ),
                        source_references=source_refs,
                    )
                )

    def _check_medication_subfields(
        self, data: NormalizedClinicalData, issues: list[ValidationIssue]
    ) -> None:
        """Check that medications have strength, dosage, route, and frequency.

        Strength (per-unit concentration) and dosage (administered amount) are
        independently required.  Strength is never accepted as proof of
        dosage: a medication with strength but no documented dose still
        produces a missing-dosage warning.
        """
        for med in data.medications:
            med_name = med.name.selected_value or (med.name.values[0] if med.name.values else "unknown")
            for subfield, rationale in REQUIRED_MEDICATION_SUBFIELDS:
                nv_map = {
                    "strength": med.strength,
                    "dosage": med.dosage,
                    "route": med.route,
                    "frequency": med.frequency,
                }
                nv = nv_map.get(subfield)
                if nv is None:
                    continue
                if nv.status in ("unknown", "conflicting"):
                    source_refs = [sr.source_reference for sr in nv.source_references]
                    issues.append(
                        ValidationIssue(
                            severity="warning",
                            field="discharge_medications." + subfield,
                            description=(
                                f"Medication missing {subfield}: {rationale}. "
                                f"Medication name: '{med_name}'."
                            ),
                            source_references=source_refs,
                            section=self.SECTION_MEDICATIONS,
                        )
                    )

    def _check_allergy_information(
        self, data: NormalizedClinicalData, issues: list[ValidationIssue]
    ) -> None:
        """Check allergy information. Missing allergy info is info-only,
        NOT interpreted as "no known allergies"."""
        if not data.allergies:
            issues.append(
                ValidationIssue(
                    severity="info",
                    field="allergies",
                    description=(
                        "No allergy information documented. "
                        "This absence of documentation should not be interpreted as "
                        "absence of allergy; clinician should verify allergy status."
                    ),
                    section=self.SECTION_MEDICATIONS,
                )
            )
        else:
            for allergy in data.allergies:
                if allergy.allergen.status in ("unknown", "conflicting"):
                    source_refs = [sr.source_reference for sr in allergy.allergen.source_references]
                    issues.append(
                        ValidationIssue(
                            severity="warning",
                            field="allergies",
                            description=(
                                f"Allergy allergen missing or conflicting: "
                                f"{'; '.join(allergy.allergen.values) if allergy.allergen.values else 'not documented'}"
                            ),
                            source_references=source_refs,
                        )
                    )

    def _check_investigation_units(
        self, data: NormalizedClinicalData, issues: list[ValidationIssue]
    ) -> None:
        """Check that investigations have units when results are present."""
        for inv in data.investigations:
            inv_name = inv.name.selected_value or (
                inv.name.values[0] if inv.name.values else "unknown"
            )
            if re.search(
                r"\b(?:x-ray|ct\s+scan|mri|ultrasound)\b",
                inv_name,
                re.IGNORECASE,
            ):
                continue
            if inv.result.status == "present" and inv.unit.status in ("unknown", "conflicting"):
                source_refs = [sr.source_reference for sr in inv.unit.source_references]
                issues.append(
                    ValidationIssue(
                        severity="warning",
                        field="investigations.unit",
                        description=(
                            f"Investigation '{inv_name}' missing unit of measurement. "
                            "Result cannot be interpreted without units."
                        ),
                        source_references=source_refs,
                        section=self.SECTION_INVESTIGATIONS,
                    )
                )

    def _check_draft_source_references(
        self, draft: StructuredDischargeDraft, issues: list[ValidationIssue]
    ) -> None:
        """Check that draft sections with content have supporting source references."""
        section_key_to_name = {
            self.SECTION_PATIENT_ENCOUNTER: "Patient and encounter details",
            self.SECTION_ADMISSION: "Admission details",
            self.SECTION_DIAGNOSIS: "Final diagnosis",
            self.SECTION_HISTORY: "Clinical history",
            self.SECTION_EXAMINATION: "Examination findings",
            self.SECTION_INVESTIGATIONS: "Investigations",
            self.SECTION_PROCEDURES: "Procedures and treatment",
            self.SECTION_MEDICATIONS: "Discharge medications",
            self.SECTION_FOLLOW_UP: "Follow-up instructions",
        }

        for section_key, section in draft.sections.items():
            section_name = section_key_to_name.get(section_key, section_key)
            # Skip sections that explicitly say "No X documented" or "Not documented"
            if self._is_empty_placeholder(section.text):
                continue
            if not section.source_references:
                issues.append(
                    ValidationIssue(
                        severity="warning",
                        field=section_key,
                        description=(
                            f"Draft section '{section_name}' contains content "
                            "but has no supporting source references."
                        ),
                        section=section_key,
                    )
                )

    @staticmethod
    def _is_empty_placeholder(text: str) -> bool:
        """Check if section text is an empty placeholder."""
        lower = text.strip().lower()
        empty_phrases = [
            "not documented",
            "no final diagnosis documented.",
            "no clinical history documented.",
            "no examination findings documented.",
            "no investigations documented.",
            "no procedures documented.",
            "no discharge medications documented.",
            "no follow-up instructions documented.",
        ]
        return lower in empty_phrases or lower == ""

    def _check_unresolved_missing_info(
        self, draft: StructuredDischargeDraft, issues: list[ValidationIssue]
    ) -> None:
        """Check for unresolved missing-information fields in draft sections."""
        for section_key, section in draft.sections.items():
            for missing_field in section.missing_information:
                issues.append(
                    ValidationIssue(
                        severity="warning",
                        field=section_key,
                        description=(
                            f"Unresolved missing information in {section_key}: {missing_field}"
                        ),
                        section=section_key,
                    )
                )

    def _check_provider_evidence_not_verified(
        self,
        data: NormalizedClinicalData,
        draft: StructuredDischargeDraft,
        issues: list[ValidationIssue],
    ) -> None:
        """Flag any NormalizedValue whose evidence is AI-derived ('provider').

        Provider-generated content is NOT independently verified evidence.
        It must not be silently accepted as clinically verified. Flag each
        such value as a warning requiring clinician review.
        """

        def _check_normalized_value(
            field_path: str, nv: NormalizedValue, section: str
        ) -> None:
            """Check a NormalizedValue for provider-sourced evidence.

            field_path should be a schema path (e.g. "final_diagnosis.name")
            without dynamic suffixes. The normalized value is included in
            the description for traceability.
            """
            provider_refs = [
                er
                for er in nv.evidence_references
                if er.evidence_source == "provider"
            ]
            source_refs = [er.source_reference for er in provider_refs] if provider_refs else []

            # Build description with value information
            val_str = nv.selected_value or ', '.join(nv.values) or 'not documented'
            description = (
                f"Value '{val_str}' in {field_path} is supported by "
                f"AI-provider-derived evidence only. This content is not "
                f"independently verified and requires clinician confirmation."
            )

            if provider_refs:
                issues.append(
                    ValidationIssue(
                        severity="warning",
                        field=field_path,
                        description=description,
                        source_references=source_refs,
                        section=section,
                    )
                )

        for entry in data.history:
            _check_normalized_value(f"history.{entry.category}", entry.text, self.SECTION_HISTORY)

        for sym in data.symptoms:
            _check_normalized_value("symptoms.name", sym.name, self.SECTION_EXAMINATION)

        for finding in data.examination_findings:
            _check_normalized_value("examination_findings.finding", finding.finding, self.SECTION_EXAMINATION)

        for inv in data.investigations:
            _check_normalized_value("investigations.name", inv.name, self.SECTION_INVESTIGATIONS)
            _check_normalized_value("investigations.result", inv.result, self.SECTION_INVESTIGATIONS)

        for proc in data.procedures:
            _check_normalized_value("procedures.name", proc.name, self.SECTION_PROCEDURES)

        for med in data.medications:
            _check_normalized_value("medications.name", med.name, self.SECTION_MEDICATIONS)
            _check_normalized_value("medications.dosage", med.dosage, self.SECTION_MEDICATIONS)
            _check_normalized_value("medications.route", med.route, self.SECTION_MEDICATIONS)
            _check_normalized_value("medications.frequency", med.frequency, self.SECTION_MEDICATIONS)

        for allergy in data.allergies:
            _check_normalized_value(f"allergies.{allergy.allergen.selected_value or 'unknown'}", allergy.allergen, self.SECTION_MEDICATIONS)

        for fu in data.follow_up:
            _check_normalized_value(f"follow_up.text", fu.text, self.SECTION_FOLLOW_UP)
            _check_normalized_value(f"follow_up.due_date", fu.due_date, self.SECTION_FOLLOW_UP)

        # Also check draft section evidence_references
        for section_key, section in draft.sections.items():
            provider_refs = [
                er for er in section.evidence_references if er.evidence_source == "provider"
            ]
            if provider_refs:
                source_refs = [er.source_reference for er in provider_refs]
                issues.append(
                    ValidationIssue(
                        severity="warning",
                        field=section_key,
                        description=(
                            f"Draft section '{section_key}' contains AI-provider-derived evidence "
                            "that is not independently verified. Clinician confirmation required."
                        ),
                        source_references=source_refs,
                        section=section_key,
                    )
                )

    def _check_negated_values_not_treated_as_present(
        self,
        data: NormalizedClinicalData,
        draft: StructuredDischargeDraft,
        issues: list[ValidationIssue],
    ) -> None:
        """Flag NormalizedValue fields where the value is negated but still
        marked as present.

        A negated value (e.g. "no penicillin allergy") means the clinical
        fact is NOT present. Treating it as present would be clinically
        dangerous.
        """

        def _check_normalized_value(
            field_path: str, nv: NormalizedValue, section: str
        ) -> None:
            if nv.negation == "negated" and nv.status in ("present", "conflicting"):
                source_refs = [er.source_reference for er in nv.evidence_references]
                issues.append(
                    ValidationIssue(
                        severity="warning",
                        field=field_path,
                        description=(
                            f"Value '{nv.selected_value or ', '.join(nv.values) or 'not documented'}' "
                            f"in {field_path} is negated in the source text "
                            f"(e.g. 'no {nv.selected_value or nv.values[0] if nv.values else ''}'), "
                            f"but is marked as present. This should not be treated as a confirmed "
                            f"clinical finding."
                        ),
                        source_references=source_refs,
                        section=section,
                    )
                )

        # Check all NormalizedValue fields
        demo = data.patient_demographics
        _check_normalized_value("patient_demographics.name", demo.name, self.SECTION_PATIENT_ENCOUNTER)
        _check_normalized_value("patient_demographics.date_of_birth", demo.date_of_birth, self.SECTION_PATIENT_ENCOUNTER)
        _check_normalized_value("patient_demographics.age", demo.age, self.SECTION_PATIENT_ENCOUNTER)
        _check_normalized_value("patient_demographics.gender", demo.gender, self.SECTION_PATIENT_ENCOUNTER)
        _check_normalized_value("patient_demographics.medical_record_number", demo.medical_record_number, self.SECTION_PATIENT_ENCOUNTER)
        _check_normalized_value("patient_demographics.ipd_number", demo.ipd_number, self.SECTION_PATIENT_ENCOUNTER)

        # Validate age plausibility and explicit-vs-derived conflicts
        age_nv = demo.age
        if age_nv.status == "present" and age_nv.selected_value:
            try:
                age_val = int(str(age_nv.selected_value).split()[0])
                if age_val < 0 or age_val > 150:
                    issues.append(
                        ValidationIssue(
                            severity="warning",
                            field="patient_demographics.age",
                            description=(
                                f"Implausible age value '{age_nv.selected_value}' - "
                                f"age outside plausible range (0-150)."
                            ),
                            source_references=[
                                sr.source_reference for sr in age_nv.source_references
                            ],
                            section=self.SECTION_PATIENT_ENCOUNTER,
                        )
                    )
            except (ValueError, AttributeError):
                pass

        # Check explicit age vs DOB-derived age conflict
        dates = data.encounter_dates
        if (
            age_nv.status == "present"
            and demo.date_of_birth.status == "present"
            and dates.admission_date.status == "present"
        ):
            try:
                from datetime import datetime as _dt
                dob = _dt.strptime(demo.date_of_birth.selected_value.strip(), "%d/%m/%Y").date()
                adm = _dt.strptime(dates.admission_date.selected_value.strip(), "%d/%m/%Y").date()
                derived_years = adm.year - dob.year
                if (adm.month, adm.day) < (dob.month, dob.day):
                    derived_years -= 1
                explicit_years = int(str(age_nv.selected_value).split()[0])
                if abs(explicit_years - derived_years) > 1:
                    issues.append(
                        ValidationIssue(
                            severity="warning",
                            field="patient_demographics.age",
                            description=(
                                f"Explicitly documented age ({explicit_years} years) conflicts "
                                f"with DOB-derived age ({derived_years} years). "
                                f"Review for accuracy."
                            ),
                            source_references=[
                                sr.source_reference for sr in age_nv.source_references
                            ],
                            section=self.SECTION_PATIENT_ENCOUNTER,
                        )
                    )
            except (ValueError, AttributeError):
                pass

        # Check IPD number not conflated with MRN
        if (
            demo.ipd_number.status == "present"
            and demo.medical_record_number.status == "present"
            and demo.ipd_number.selected_value
            and demo.medical_record_number.selected_value
            and demo.ipd_number.selected_value == demo.medical_record_number.selected_value
        ):
            issues.append(
                ValidationIssue(
                    severity="warning",
                    field="patient_demographics.ipd_number",
                    description=(
                        "IPD number matches MRN value - possible field conflation. "
                        "IPD number and MRN should be distinct identifiers."
                    ),
                    source_references=[
                        sr.source_reference for sr in demo.ipd_number.source_references
                    ],
                    section=self.SECTION_PATIENT_ENCOUNTER,
                )
            )

        for dx in data.diagnoses:
            _check_normalized_value(f"final_diagnosis.name[{dx.name.selected_value or 'unknown'}]", dx.name, self.SECTION_DIAGNOSIS)
            _check_normalized_value(f"final_diagnosis.code[{dx.code.selected_value or 'unknown'}]", dx.code, self.SECTION_DIAGNOSIS)

        for entry in data.history:
            _check_normalized_value(f"history.{entry.category}", entry.text, self.SECTION_HISTORY)

        for sym in data.symptoms:
            _check_normalized_value(f"symptoms.{sym.name.selected_value or 'unknown'}", sym.name, self.SECTION_EXAMINATION)

        for finding in data.examination_findings:
            _check_normalized_value(f"examination_findings.{finding.system}", finding.finding, self.SECTION_EXAMINATION)

        for inv in data.investigations:
            _check_normalized_value(f"investigations.{inv.name.selected_value or 'unknown'}", inv.name, self.SECTION_INVESTIGATIONS)
            _check_normalized_value(f"investigations.{inv.name.selected_value or 'unknown'}.result", inv.result, self.SECTION_INVESTIGATIONS)

        for proc in data.procedures:
            _check_normalized_value(f"procedures.{proc.name.selected_value or 'unknown'}", proc.name, self.SECTION_PROCEDURES)

        for med in data.medications:
            _check_normalized_value(f"medications.{med.name.selected_value or 'unknown'}", med.name, self.SECTION_MEDICATIONS)
            _check_normalized_value(f"medications.{med.name.selected_value or 'unknown'}.dosage", med.dosage, self.SECTION_MEDICATIONS)
            _check_normalized_value(f"medications.{med.name.selected_value or 'unknown'}.route", med.route, self.SECTION_MEDICATIONS)
            _check_normalized_value(f"medications.{med.name.selected_value or 'unknown'}.frequency", med.frequency, self.SECTION_MEDICATIONS)

        for allergy in data.allergies:
            _check_normalized_value(f"allergies.{allergy.allergen.selected_value or 'unknown'}", allergy.allergen, self.SECTION_MEDICATIONS)

        for fu in data.follow_up:
            _check_normalized_value(f"follow_up.text", fu.text, self.SECTION_FOLLOW_UP)
            _check_normalized_value(f"follow_up.due_date", fu.due_date, self.SECTION_FOLLOW_UP)

    def _check_historical_conditions_not_treated_as_current(
        self,
        data: NormalizedClinicalData,
        draft: StructuredDischargeDraft,
        issues: list[ValidationIssue],
    ) -> None:
        """Flag values that are marked as historical but used as current.

        A historical condition (e.g. "history of diabetes") should not be
        treated as a current active condition. This check flags NormalizedValue
        instances where temporality is "historical" but the value is still
        marked as present/active.
        """

        def _check_normalized_value(
            field_path: str, nv: NormalizedValue, section: str
        ) -> None:
            if nv.temporality == "historical" and nv.status in ("present", "conflicting"):
                source_refs = [er.source_reference for er in nv.evidence_references]
                issues.append(
                    ValidationIssue(
                        severity="warning",
                        field=field_path,
                        description=(
                            f"Value '{nv.selected_value or ', '.join(nv.values) or 'not documented'}' "
                            f"in {field_path} is documented as a historical condition "
                            f"but is marked as present. Historical conditions should not "
                            f"be treated as current active conditions."
                        ),
                        source_references=source_refs,
                        section=section,
                    )
                )

        # Check all NormalizedValue fields
        demo = data.patient_demographics
        _check_normalized_value("patient_demographics.name", demo.name, self.SECTION_PATIENT_ENCOUNTER)
        _check_normalized_value("patient_demographics.date_of_birth", demo.date_of_birth, self.SECTION_PATIENT_ENCOUNTER)
        _check_normalized_value("patient_demographics.age", demo.age, self.SECTION_PATIENT_ENCOUNTER)
        _check_normalized_value("patient_demographics.gender", demo.gender, self.SECTION_PATIENT_ENCOUNTER)
        _check_normalized_value("patient_demographics.medical_record_number", demo.medical_record_number, self.SECTION_PATIENT_ENCOUNTER)
        _check_normalized_value("patient_demographics.ipd_number", demo.ipd_number, self.SECTION_PATIENT_ENCOUNTER)

        # Validate age plausibility and explicit-vs-derived conflicts
        age_nv = demo.age
        if age_nv.status == "present" and age_nv.selected_value:
            try:
                age_val = int(str(age_nv.selected_value).split()[0])
                if age_val < 0 or age_val > 150:
                    issues.append(
                        ValidationIssue(
                            severity="warning",
                            field="patient_demographics.age",
                            description=(
                                f"Implausible age value '{age_nv.selected_value}' - "
                                f"age outside plausible range (0-150)."
                            ),
                            source_references=[
                                sr.source_reference for sr in age_nv.source_references
                            ],
                            section=self.SECTION_PATIENT_ENCOUNTER,
                        )
                    )
            except (ValueError, AttributeError):
                pass

        # Check explicit age vs DOB-derived age conflict
        dates = data.encounter_dates
        if (
            age_nv.status == "present"
            and demo.date_of_birth.status == "present"
            and dates.admission_date.status == "present"
        ):
            try:
                from datetime import datetime as _dt
                dob = _dt.strptime(demo.date_of_birth.selected_value.strip(), "%d/%m/%Y").date()
                adm = _dt.strptime(dates.admission_date.selected_value.strip(), "%d/%m/%Y").date()
                derived_years = adm.year - dob.year
                if (adm.month, adm.day) < (dob.month, dob.day):
                    derived_years -= 1
                explicit_years = int(str(age_nv.selected_value).split()[0])
                if abs(explicit_years - derived_years) > 1:
                    issues.append(
                        ValidationIssue(
                            severity="warning",
                            field="patient_demographics.age",
                            description=(
                                f"Explicitly documented age ({explicit_years} years) conflicts "
                                f"with DOB-derived age ({derived_years} years). "
                                f"Review for accuracy."
                            ),
                            source_references=[
                                sr.source_reference for sr in age_nv.source_references
                            ],
                            section=self.SECTION_PATIENT_ENCOUNTER,
                        )
                    )
            except (ValueError, AttributeError):
                pass

        # Check IPD number not conflated with MRN
        if (
            demo.ipd_number.status == "present"
            and demo.medical_record_number.status == "present"
            and demo.ipd_number.selected_value
            and demo.medical_record_number.selected_value
            and demo.ipd_number.selected_value == demo.medical_record_number.selected_value
        ):
            issues.append(
                ValidationIssue(
                    severity="warning",
                    field="patient_demographics.ipd_number",
                    description=(
                        "IPD number matches MRN value - possible field conflation. "
                        "IPD number and MRN should be distinct identifiers."
                    ),
                    source_references=[
                        sr.source_reference for sr in demo.ipd_number.source_references
                    ],
                    section=self.SECTION_PATIENT_ENCOUNTER,
                )
            )

        for dx in data.diagnoses:
            _check_normalized_value(f"final_diagnosis.name[{dx.name.selected_value or 'unknown'}]", dx.name, self.SECTION_DIAGNOSIS)
            _check_normalized_value(f"final_diagnosis.code[{dx.code.selected_value or 'unknown'}]", dx.code, self.SECTION_DIAGNOSIS)

        for entry in data.history:
            _check_normalized_value(f"history.{entry.category}", entry.text, self.SECTION_HISTORY)

        for sym in data.symptoms:
            _check_normalized_value(f"symptoms.{sym.name.selected_value or 'unknown'}", sym.name, self.SECTION_EXAMINATION)

        for finding in data.examination_findings:
            _check_normalized_value(f"examination_findings.{finding.system}", finding.finding, self.SECTION_EXAMINATION)

        for inv in data.investigations:
            _check_normalized_value(f"investigations.{inv.name.selected_value or 'unknown'}", inv.name, self.SECTION_INVESTIGATIONS)
            _check_normalized_value(f"investigations.{inv.name.selected_value or 'unknown'}.result", inv.result, self.SECTION_INVESTIGATIONS)

        for proc in data.procedures:
            _check_normalized_value(f"procedures.{proc.name.selected_value or 'unknown'}", proc.name, self.SECTION_PROCEDURES)

        for med in data.medications:
            _check_normalized_value(f"medications.{med.name.selected_value or 'unknown'}", med.name, self.SECTION_MEDICATIONS)
            _check_normalized_value(f"medications.{med.name.selected_value or 'unknown'}.dosage", med.dosage, self.SECTION_MEDICATIONS)
            _check_normalized_value(f"medications.{med.name.selected_value or 'unknown'}.route", med.route, self.SECTION_MEDICATIONS)
            _check_normalized_value(f"medications.{med.name.selected_value or 'unknown'}.frequency", med.frequency, self.SECTION_MEDICATIONS)

        for allergy in data.allergies:
            _check_normalized_value(f"allergies.{allergy.allergen.selected_value or 'unknown'}", allergy.allergen, self.SECTION_MEDICATIONS)

        for fu in data.follow_up:
            _check_normalized_value(f"follow_up.text", fu.text, self.SECTION_FOLLOW_UP)
            _check_normalized_value(f"follow_up.due_date", fu.due_date, self.SECTION_FOLLOW_UP)

    @staticmethod
    def _determine_status(
        issues: list[ValidationIssue],
    ) -> tuple[Literal["valid", "info_only", "warnings", "errors", "critical"], bool]:
        """Determine overall validation status from issues.

        Returns the clinical severity status and a clinical readiness indicator.
        The indicator is not a workflow permission.
        """
        severities = [issue.severity for issue in issues]

        if "critical" in severities:
            return "critical", False
        if "error" in severities:
            return "errors", False
        if "warning" in severities:
            return "warnings", True
        if "info" in severities:
            return "info_only", True
        return "valid", True

    @staticmethod
    def _build_summary(
        status: Literal["valid", "info_only", "warnings", "errors", "critical"],
        issues: list[ValidationIssue],
    ) -> str:
        """Build a human-readable summary of the validation outcome."""
        counts = Counter(issue.severity for issue in issues)
        total = len(issues)
        if status == "valid":
            return "Draft passed validation. No issues found."
        if status == "info_only":
            return f"Draft validated with {counts['info']} informational issue(s). Can proceed to review."
        if status == "warnings":
            return (
                f"Draft validated with {counts['warning']} warning(s) and "
                f"{counts['info']} informational issue(s). "
                "Can proceed to review with clinician awareness."
            )
        if status == "errors":
            return (
                f"Draft has {total} issue(s): {counts['error']} error(s), "
                f"{counts['warning']} warning(s), and {counts['info']} informational issue(s). "
                "Doctor review is available; unresolved findings require explicit acknowledgment for approval."
            )
        return (
            f"Draft has {total} issue(s): {counts['critical']} critical issue(s), "
            f"{counts['error']} error(s), {counts['warning']} warning(s), and "
            f"{counts['info']} informational issue(s). Doctor review is available; "
            "unresolved findings require explicit acknowledgment for approval."
        )
