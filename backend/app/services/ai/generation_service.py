from __future__ import annotations

from abc import ABC, abstractmethod
from uuid import UUID

from app.services.ai.contracts import GenerationResult, StructuredDischargeDraft, DraftSection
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


class GenerationServiceInterface(ABC):
    """Abstract interface for structured discharge-summary draft generation.

    Implementations consume a NormalizationResult and produce a
    GenerationResult containing a StructuredDischargeDraft. Keep independent
    of any real LLM or external AI provider.
    """

    @abstractmethod
    def generate(self, normalization_result: NormalizationResult) -> GenerationResult:
        """Generate a structured discharge-summary draft from normalized data.

        Args:
            normalization_result: Result from the normalization service,
                containing NormalizedClinicalData with source traceability
                and conflict information.

        Returns:
            GenerationResult with a StructuredDischargeDraft whose status is
            always "draft" (never "approved" or "final").
        """
        raise NotImplementedError


class GenerationService(GenerationServiceInterface):
    """Deterministic mock generation service for testing and wiring.

    Builds structured draft sections from NormalizedClinicalData without
    making any network calls or using any clinical knowledge. Safe for tests
    and local development.
    """

    PROVIDER_NAME = "mock"
    MODEL_NAME = "mock-generation-v1"

    # Section keys for the structured draft
    SECTION_PATIENT_ENCOUNTER = PATIENT_AND_ENCOUNTER_DETAILS
    SECTION_ADMISSION = ADMISSION_DETAILS
    SECTION_DIAGNOSIS = FINAL_DIAGNOSIS
    SECTION_HISTORY = CLINICAL_HISTORY
    SECTION_EXAMINATION = EXAMINATION_FINDINGS
    SECTION_INVESTIGATIONS = INVESTIGATIONS
    SECTION_PROCEDURES = PROCEDURES_AND_TREATMENT
    SECTION_MEDICATIONS = DISCHARGE_MEDICATIONS
    SECTION_FOLLOW_UP = FOLLOW_UP_INSTRUCTIONS

    def __init__(self) -> None:
        self.call_count = 0
        self.last_encounter_id: UUID | None = None

    def generate(self, normalization_result: NormalizationResult) -> GenerationResult:
        """Generate a structured discharge-summary draft from normalized data.

        Never invents values for missing clinical information. Never silently
        resolves conflicting values. The draft status is always "draft".
        """
        self.call_count += 1
        self.last_encounter_id = normalization_result.encounter_id

        data: NormalizedClinicalData = normalization_result.data

        sections: dict[str, DraftSection] = {}

        # Patient and encounter details
        sections[self.SECTION_PATIENT_ENCOUNTER] = self._build_patient_encounter_section(data)

        # Admission details
        sections[self.SECTION_ADMISSION] = self._build_admission_section(data)

        # Final diagnosis
        sections[self.SECTION_DIAGNOSIS] = self._build_diagnosis_section(data)

        # Clinical history
        sections[self.SECTION_HISTORY] = self._build_history_section(data)

        # Examination findings
        sections[self.SECTION_EXAMINATION] = self._build_examination_section(data)

        # Investigations
        sections[self.SECTION_INVESTIGATIONS] = self._build_investigations_section(data)

        # Procedures and treatment
        sections[self.SECTION_PROCEDURES] = self._build_procedures_section(data)

        # Discharge medications
        sections[self.SECTION_MEDICATIONS] = self._build_medications_section(data)

        # Follow-up instructions
        sections[self.SECTION_FOLLOW_UP] = self._build_follow_up_section(data)

        # Collect global warnings from normalization
        global_warnings = list(normalization_result.warnings)
        if normalization_result.errors:
            global_warnings.extend(normalization_result.errors)

        # Collect all source references
        input_artifact_ids: list[UUID] = []
        seen_ids: set[UUID] = set()
        for ref in data.source_references:
            # Extract UUID from "upload:{uuid}" references
            if ref.startswith("upload:"):
                try:
                    uid = UUID(ref.split(":", 1)[1])
                    if uid not in seen_ids:
                        seen_ids.add(uid)
                        input_artifact_ids.append(uid)
                except ValueError:
                    pass

        draft = StructuredDischargeDraft(
            status="draft",  # Always draft, never approved or final
            sections=sections,
            global_warnings=global_warnings,
            requires_clinician_review=True,
        )

        return GenerationResult(
            provider=self.PROVIDER_NAME,
            model=self.MODEL_NAME,
            draft=draft,
            input_artifact_ids=input_artifact_ids,
        )

    # ------------------------------------------------------------------
    # Section builders
    # ------------------------------------------------------------------

    def _format_normalized_value(self, nv: NormalizedValue) -> str:
        """Format a NormalizedValue into human-readable text.

        Never invents values. Conflicting values are listed explicitly.
        Missing values are marked as "not documented".
        """
        if nv.status == "conflicting":
            values = "; ".join(nv.values)
            return f"Conflicting values documented: {values}"
        if nv.status == "present" and nv.selected_value:
            return nv.selected_value
        if nv.status == "absent":
            return "Not present"
        return "Not documented"

    def _source_refs_from_nv(self, nv: NormalizedValue) -> list[str]:
        """Extract source reference strings from a NormalizedValue."""
        return [sr.source_reference for sr in nv.source_references]

    def _evidence_refs_from_nv(self, nv: NormalizedValue) -> list[EvidenceReference]:
        """Extract detailed evidence references from a NormalizedValue."""
        return list(nv.evidence_references)

    def _dedupe_evidence_refs(
        self, refs: list[EvidenceReference]
    ) -> list[EvidenceReference]:
        """Deduplicate evidence references by source_reference."""
        seen: set[str] = set()
        result: list[EvidenceReference] = []
        for ref in refs:
            if ref.source_reference not in seen:
                seen.add(ref.source_reference)
                result.append(ref)
        return result

    def _build_patient_encounter_section(self, data: NormalizedClinicalData) -> DraftSection:
        demo = data.patient_demographics
        parts: list[str] = []
        source_refs: list[str] = []
        evidence_refs: list[EvidenceReference] = []
        missing: list[str] = []
        conflicts: list[str] = []

        name_text = self._format_normalized_value(demo.name)
        parts.append(f"Patient Name: {name_text}")
        source_refs.extend(self._source_refs_from_nv(demo.name))
        evidence_refs.extend(self._evidence_refs_from_nv(demo.name))
        if demo.name.status == "unknown":
            missing.append("patient name")
        if demo.name.status == "conflicting":
            conflicts.append("patient name")

        dob_text = self._format_normalized_value(demo.date_of_birth)
        parts.append(f"Date of Birth: {dob_text}")
        source_refs.extend(self._source_refs_from_nv(demo.date_of_birth))
        evidence_refs.extend(self._evidence_refs_from_nv(demo.date_of_birth))
        if demo.date_of_birth.status == "unknown":
            missing.append("date of birth")
        if demo.date_of_birth.status == "conflicting":
            conflicts.append("date of birth")

        gender_text = self._format_normalized_value(demo.gender)
        parts.append(f"Gender: {gender_text}")
        source_refs.extend(self._source_refs_from_nv(demo.gender))
        evidence_refs.extend(self._evidence_refs_from_nv(demo.gender))
        if demo.gender.status == "unknown":
            missing.append("gender")
        if demo.gender.status == "conflicting":
            conflicts.append("gender")

        mrn_text = self._format_normalized_value(demo.medical_record_number)
        parts.append(f"Medical Record Number: {mrn_text}")
        source_refs.extend(self._source_refs_from_nv(demo.medical_record_number))
        evidence_refs.extend(self._evidence_refs_from_nv(demo.medical_record_number))
        if demo.medical_record_number.status == "unknown":
            missing.append("medical record number")
        if demo.medical_record_number.status == "conflicting":
            conflicts.append("medical record number")

        age_text = self._format_normalized_value(demo.age)
        parts.append(f"Age: {age_text}")
        source_refs.extend(self._source_refs_from_nv(demo.age))
        evidence_refs.extend(self._evidence_refs_from_nv(demo.age))
        if demo.age.status == "unknown":
            missing.append("age")
        if demo.age.status == "conflicting":
            conflicts.append("age")

        ipd_text = self._format_normalized_value(demo.ipd_number)
        parts.append(f"IPD Number: {ipd_text}")
        source_refs.extend(self._source_refs_from_nv(demo.ipd_number))
        evidence_refs.extend(self._evidence_refs_from_nv(demo.ipd_number))
        if demo.ipd_number.status == "unknown":
            missing.append("ipd number")
        if demo.ipd_number.status == "conflicting":
            conflicts.append("ipd number")

        return DraftSection(
            text=" | ".join(parts),
            source_references=sorted(set(source_refs)),
            evidence_references=self._dedupe_evidence_refs(evidence_refs),
            missing_information=missing,
            conflicts=conflicts,
        )

    def _build_admission_section(self, data: NormalizedClinicalData) -> DraftSection:
        dates = data.encounter_dates
        parts: list[str] = []
        source_refs: list[str] = []
        evidence_refs: list[EvidenceReference] = []
        missing: list[str] = []
        conflicts: list[str] = []

        adm_text = self._format_normalized_value(dates.admission_date)
        parts.append(f"Admission Date: {adm_text}")
        source_refs.extend(self._source_refs_from_nv(dates.admission_date))
        evidence_refs.extend(self._evidence_refs_from_nv(dates.admission_date))
        if dates.admission_date.status == "unknown":
            missing.append("admission date")
        if dates.admission_date.status == "conflicting":
            conflicts.append("admission date")

        disc_text = self._format_normalized_value(dates.discharge_date)
        parts.append(f"Discharge Date: {disc_text}")
        source_refs.extend(self._source_refs_from_nv(dates.discharge_date))
        evidence_refs.extend(self._evidence_refs_from_nv(dates.discharge_date))
        if dates.discharge_date.status == "unknown":
            missing.append("discharge date")
        if dates.discharge_date.status == "conflicting":
            conflicts.append("discharge date")

        return DraftSection(
            text=" | ".join(parts),
            source_references=sorted(set(source_refs)),
            evidence_references=self._dedupe_evidence_refs(evidence_refs),
            missing_information=missing,
            conflicts=conflicts,
        )

    def _build_diagnosis_section(self, data: NormalizedClinicalData) -> DraftSection:
        parts: list[str] = []
        source_refs: list[str] = []
        evidence_refs: list[EvidenceReference] = []
        missing: list[str] = []
        conflicts: list[str] = []

        final_diagnoses = [
            dx for dx in data.diagnoses
            if dx.name.negation not in ("uncertain", "negated")
        ]
        provisional_diagnoses = [
            dx for dx in data.diagnoses
            if dx.name.negation == "uncertain"
        ]
        if not final_diagnoses:
            parts.append("No confirmed final diagnosis documented.")
            missing.append("final diagnosis")

        for dx in final_diagnoses:
            name_text = self._format_normalized_value(dx.name)
            code_text = self._format_normalized_value(dx.code)
            parts.append(f"Diagnosis: {name_text} (Code: {code_text})")
            source_refs.extend(self._source_refs_from_nv(dx.name))
            evidence_refs.extend(self._evidence_refs_from_nv(dx.name))
            source_refs.extend(self._source_refs_from_nv(dx.code))
            evidence_refs.extend(self._evidence_refs_from_nv(dx.code))
            if dx.name.status == "conflicting":
                conflicts.append("final diagnosis name")
            if dx.code.status == "conflicting":
                conflicts.append("final diagnosis code")

        for dx in provisional_diagnoses:
            name_text = self._format_normalized_value(dx.name)
            parts.append(f"Provisional diagnosis (unconfirmed): {name_text}")
            source_refs.extend(self._source_refs_from_nv(dx.name))
            evidence_refs.extend(self._evidence_refs_from_nv(dx.name))

        return DraftSection(
            text=" | ".join(parts),
            source_references=sorted(set(source_refs)),
            evidence_references=self._dedupe_evidence_refs(evidence_refs),
            missing_information=missing,
            conflicts=conflicts,
        )

    def _build_history_section(self, data: NormalizedClinicalData) -> DraftSection:
        parts: list[str] = []
        source_refs: list[str] = []
        evidence_refs: list[EvidenceReference] = []
        missing: list[str] = []
        conflicts: list[str] = []

        if not data.history:
            parts.append("No clinical history documented.")
            missing.append("clinical history")
        else:
            for entry in data.history:
                if entry.text.negation == "negated" and entry.text.selected_value:
                    text_val = entry.text.selected_value
                else:
                    text_val = self._format_normalized_value(entry.text)
                parts.append(f"{entry.category}: {text_val}")
                source_refs.extend(self._source_refs_from_nv(entry.text))
                evidence_refs.extend(self._evidence_refs_from_nv(entry.text))
                if entry.text.status == "conflicting":
                    conflicts.append(f"{entry.category} history")

        return DraftSection(
            text=" | ".join(parts),
            source_references=sorted(set(source_refs)),
            evidence_references=self._dedupe_evidence_refs(evidence_refs),
            missing_information=missing,
            conflicts=conflicts,
        )

    def _build_examination_section(self, data: NormalizedClinicalData) -> DraftSection:
        parts: list[str] = []
        source_refs: list[str] = []
        evidence_refs: list[EvidenceReference] = []
        missing: list[str] = []
        conflicts: list[str] = []

        if not data.examination_findings:
            parts.append("No examination findings documented.")
            missing.append("examination findings")
        else:
            for finding in data.examination_findings:
                finding_text = self._format_normalized_value(finding.finding)
                parts.append(f"{finding.system}: {finding_text}")
                source_refs.extend(self._source_refs_from_nv(finding.finding))
                evidence_refs.extend(self._evidence_refs_from_nv(finding.finding))
                if finding.status == "conflicting":
                    conflicts.append(f"{finding.system} examination finding")

        return DraftSection(
            text=" | ".join(parts),
            source_references=sorted(set(source_refs)),
            evidence_references=self._dedupe_evidence_refs(evidence_refs),
            missing_information=missing,
            conflicts=conflicts,
        )

    def _build_investigations_section(self, data: NormalizedClinicalData) -> DraftSection:
        parts: list[str] = []
        source_refs: list[str] = []
        evidence_refs: list[EvidenceReference] = []
        missing: list[str] = []
        conflicts: list[str] = []

        if not data.investigations:
            parts.append("No investigations documented.")
            missing.append("investigations")
        else:
            for inv in data.investigations:
                name_text = self._format_normalized_value(inv.name)
                result_text = self._format_normalized_value(inv.result)
                unit_text = self._format_normalized_value(inv.unit)
                ref_text = self._format_normalized_value(inv.reference_range)
                parts.append(
                    f"{name_text}: {result_text} {unit_text} (Reference: {ref_text})"
                )
                source_refs.extend(self._source_refs_from_nv(inv.name))
                evidence_refs.extend(self._evidence_refs_from_nv(inv.name))
                source_refs.extend(self._source_refs_from_nv(inv.result))
                evidence_refs.extend(self._evidence_refs_from_nv(inv.result))
                source_refs.extend(self._source_refs_from_nv(inv.unit))
                evidence_refs.extend(self._evidence_refs_from_nv(inv.unit))
                source_refs.extend(self._source_refs_from_nv(inv.reference_range))
                evidence_refs.extend(self._evidence_refs_from_nv(inv.reference_range))
                if inv.status == "conflicting":
                    conflicts.append(f"{name_text} investigation result")

        return DraftSection(
            text=" | ".join(parts),
            source_references=sorted(set(source_refs)),
            evidence_references=self._dedupe_evidence_refs(evidence_refs),
            missing_information=missing,
            conflicts=conflicts,
        )

    def _build_procedures_section(self, data: NormalizedClinicalData) -> DraftSection:
        parts: list[str] = []
        source_refs: list[str] = []
        evidence_refs: list[EvidenceReference] = []
        missing: list[str] = []
        conflicts: list[str] = []

        if not data.procedures:
            parts.append("No procedures documented.")
            missing.append("procedures")
        else:
            for proc in data.procedures:
                name_text = self._format_normalized_value(proc.name)
                date_text = self._format_normalized_value(proc.date)
                parts.append(f"Procedure: {name_text} (Date: {date_text})")
                source_refs.extend(self._source_refs_from_nv(proc.name))
                evidence_refs.extend(self._evidence_refs_from_nv(proc.name))
                source_refs.extend(self._source_refs_from_nv(proc.date))
                evidence_refs.extend(self._evidence_refs_from_nv(proc.date))
                if proc.status == "conflicting":
                    conflicts.append(f"{name_text} procedure")

        return DraftSection(
            text=" | ".join(parts),
            source_references=sorted(set(source_refs)),
            evidence_references=self._dedupe_evidence_refs(evidence_refs),
            missing_information=missing,
            conflicts=conflicts,
        )

    def _build_medications_section(self, data: NormalizedClinicalData) -> DraftSection:
        parts: list[str] = []
        source_refs: list[str] = []
        evidence_refs: list[EvidenceReference] = []
        missing: list[str] = []
        conflicts: list[str] = []

        if not data.medications:
            parts.append("No discharge medications documented.")
            missing.append("discharge medications")
        else:
            for med in data.medications:
                name_text = self._format_normalized_value(med.name)
                strength_text = self._format_normalized_value(med.strength)
                dosage_text = self._format_normalized_value(med.dosage)
                route_text = self._format_normalized_value(med.route)
                freq_text = self._format_normalized_value(med.frequency)
                parts.append(
                    f"Medication: {name_text} | Strength: {strength_text} | "
                    f"Dosage: {dosage_text} | Route: {route_text} | "
                    f"Frequency: {freq_text}"
                )
                source_refs.extend(self._source_refs_from_nv(med.name))
                evidence_refs.extend(self._evidence_refs_from_nv(med.name))
                source_refs.extend(self._source_refs_from_nv(med.strength))
                evidence_refs.extend(self._evidence_refs_from_nv(med.strength))
                source_refs.extend(self._source_refs_from_nv(med.dosage))
                evidence_refs.extend(self._evidence_refs_from_nv(med.dosage))
                source_refs.extend(self._source_refs_from_nv(med.route))
                evidence_refs.extend(self._evidence_refs_from_nv(med.route))
                source_refs.extend(self._source_refs_from_nv(med.frequency))
                evidence_refs.extend(self._evidence_refs_from_nv(med.frequency))
                if med.status == "conflicting":
                    conflicts.append(f"{name_text} medication")

        return DraftSection(
            text=" | ".join(parts),
            source_references=sorted(set(source_refs)),
            evidence_references=self._dedupe_evidence_refs(evidence_refs),
            missing_information=missing,
            conflicts=conflicts,
        )

    def _build_follow_up_section(self, data: NormalizedClinicalData) -> DraftSection:
        parts: list[str] = []
        source_refs: list[str] = []
        evidence_refs: list[EvidenceReference] = []
        missing: list[str] = []
        conflicts: list[str] = []

        if not data.follow_up:
            parts.append("No follow-up instructions documented.")
            missing.append("follow-up instructions")
        else:
            for fu in data.follow_up:
                text_val = self._format_normalized_value(fu.text)
                due_val = self._format_normalized_value(fu.due_date)
                parts.append(f"Follow-up: {text_val} (Due: {due_val})")
                source_refs.extend(self._source_refs_from_nv(fu.text))
                evidence_refs.extend(self._evidence_refs_from_nv(fu.text))
                source_refs.extend(self._source_refs_from_nv(fu.due_date))
                evidence_refs.extend(self._evidence_refs_from_nv(fu.due_date))
                if fu.text.status == "conflicting":
                    conflicts.append("follow-up instructions")

        return DraftSection(
            text=" | ".join(parts),
            source_references=sorted(set(source_refs)),
            evidence_references=self._dedupe_evidence_refs(evidence_refs),
            missing_information=missing,
            conflicts=conflicts,
        )
