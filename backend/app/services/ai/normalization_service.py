from __future__ import annotations

import re
from abc import ABC, abstractmethod
from datetime import date
from uuid import UUID

from app.services.ai.contracts import EncounterContext, EvidenceSourceInfo
from app.services.ai.normalization_contracts import (
    Allergy,
    Diagnosis,
    EncounterDates,
    ExaminationFinding,
    EvidenceReference,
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


class NormalizationServiceInterface(ABC):
    """Abstract interface for clinical data normalization.

    Implementations convert extracted document text and audio transcripts
    into a structured NormalizedClinicalData representation. Keep independent
    of any real LLM or external AI provider.
    """

    @abstractmethod
    def normalize(self, context: EncounterContext) -> NormalizationResult:
        """Normalize clinical information from an encounter context.

        Args:
            context: EncounterContext with artifacts and transcripts.

        Returns:
            NormalizationResult with structured clinical data, source
            traceability, and conflict information.
        """
        raise NotImplementedError


class MockNormalizationService(NormalizationServiceInterface):
    """Deterministic mock normalization service for testing and wiring.

    Uses regex pattern matching to extract clinical fields from text.
    Makes no network calls, transcribes no real audio, and contains no
    clinical knowledge - it is safe for tests and local development.
    """

    PROVIDER_NAME = "mock"
    MODEL_NAME = "mock-normalization-v1"

    # Regex patterns for deterministic extraction
    _PATTERNS = {
        "dob": re.compile(r"\b(?:DOB|date of birth)\s*:?\s*(\d{1,2}[/-]\d{1,2}[/-]\d{4})\b", re.IGNORECASE),
        "admission_date": re.compile(r"\b(?:admission|admitted)\s*:?\s*(\d{1,2}[/-]\d{1,2}[/-]\d{4})\b", re.IGNORECASE),
        "discharge_date": re.compile(r"\b(?:discharge)\s*:?\s*(\d{1,2}[/-]\d{1,2}[/-]\d{4})\b", re.IGNORECASE),
        "mrn": re.compile(r"\b(?:MRN|medical record number)\s*:?\s*([A-Z0-9-]+)\b", re.IGNORECASE),
        "gender_male": re.compile(r"\b(?:male|man)\b", re.IGNORECASE),
        "gender_female": re.compile(r"\b(?:female|woman)\b", re.IGNORECASE),
        "diagnosis": re.compile(r"\b(?:diagnosis|diagnosed with|admitting diagnosis)\s*:?\s*([^\n.]+)", re.IGNORECASE),
        "medication": re.compile(r"\b(?:medication|medicine|prescribed|take)\s*:?\s*([^\n.]+)", re.IGNORECASE),
        "allergy": re.compile(r"\b(?:allergy|allergic to)\s*:?\s*([^\n.]+)", re.IGNORECASE),
        "symptom": re.compile(r"\b(?:symptom|complains of|presents with)\s*:?\s*([^\n.]+)", re.IGNORECASE),
        "follow_up": re.compile(r"\b(?:follow.?up|return|review)\s*:?\s*([^\n.]+)", re.IGNORECASE),
    }

    def normalize(self, context: EncounterContext) -> NormalizationResult:
        """Normalize clinical information from an encounter context.

        Combines text from all document extractions and transcripts,
        extracts fields deterministically, tracks source references,
        and detects conflicts.

        Evidence provenance is preserved: each NormalizedValue retains
        EvidenceReference instances documenting whether the source was
        native text, OCR, audio transcription, or AI provider output.
        """
        data = NormalizedClinicalData(encounter_id=context.encounter_id)
        warnings: list[str] = []
        errors: list[str] = []
        source_refs: set[str] = set()

        # Collect all text sources with their source references
        text_sources: list[tuple[str, str]] = []  # (source_reference, text)

        # Build evidence source lookup: source_reference -> EvidenceSourceInfo
        # This maps each source reference to its evidence classification
        # (native/ocr/transcription/provider) and supporting metadata.
        evidence_by_ref: dict[str, EvidenceSourceInfo] = {}
        if context.document_evidence_sources:
            for upload_id, ev_list in context.document_evidence_sources.items():
                for ev in ev_list:
                    evidence_by_ref[ev.source_reference] = ev

        # Add document extraction text using page-level or upload-level source references.
        # Prefer document_page_sources (upload:{uuid}#page:{n}) when populated;
        # otherwise fall back to upload-level references from artifacts.
        artifact_map = {a.upload_id: a for a in context.artifacts}
        if context.document_page_sources:
            for upload_id, page_sources in context.document_page_sources.items():
                for source_ref, page_text in page_sources:
                    text_sources.append((source_ref, page_text))
                    source_refs.add(source_ref)
        else:
            document_artifacts = [a for a in context.artifacts if a.kind == "document"]
            for artifact in document_artifacts:
                text_sources.append((artifact.source_reference, ""))
                source_refs.add(artifact.source_reference)

        # Add audio transcripts matched by upload_id. Never use index-based matching
        # when audio artifacts exist, as a failed transcription would shift indices
        # and misattribute another file's transcript.
        audio_upload_ids = {a.upload_id for a in context.artifacts if a.kind == "audio"}

        if context.transcript_sources:
            for upload_id, transcript_text in context.transcript_sources.items():
                artifact = artifact_map.get(upload_id)
                ref = artifact.source_reference if artifact is not None else f"upload:unknown:{upload_id}"
                text_sources.append((ref, transcript_text))
                source_refs.add(ref)
                # Register transcript evidence source (not from document_evidence_sources)
                if ref not in evidence_by_ref:
                    evidence_by_ref[ref] = EvidenceSourceInfo(
                        source_reference=ref,
                        text=transcript_text,
                        evidence_source="transcription",
                    )
        elif audio_upload_ids:
            # Audio artifacts exist but no upload-ID mapping available:
            # cannot reliably attribute transcripts. Skip and warn rather than guess.
            warnings.append(
                "Audio transcripts present but upload-ID mapping unavailable; "
                "skipping unmatched transcripts to avoid misattribution."
            )
        else:
            # No audio artifacts: backward-compatible index-based matching
            # for contexts built before transcript_sources existed.
            artifact_list = list(context.artifacts)
            for i, transcript_text in enumerate(context.transcripts):
                ref = artifact_list[i].source_reference if i < len(artifact_list) else f"upload:unknown:{i}"
                text_sources.append((ref, transcript_text))
                source_refs.add(ref)
                if ref not in evidence_by_ref:
                    evidence_by_ref[ref] = EvidenceSourceInfo(
                        source_reference=ref,
                        text=transcript_text,
                        evidence_source="transcription",
                    )

        # If there are audio artifacts without successful transcripts, note missing text
        if audio_upload_ids and not context.transcript_sources:
            warnings.append("No transcribed text available for audio artifacts")

        # Extract demographics from all sources
        self._extract_demographics(data, text_sources, evidence_by_ref, warnings)
        self._extract_encounter_dates(data, text_sources, evidence_by_ref, warnings)
        self._extract_diagnoses(data, text_sources, evidence_by_ref, warnings)
        self._extract_history(data, text_sources, evidence_by_ref, warnings)
        self._extract_symptoms(data, text_sources, evidence_by_ref, warnings)
        self._extract_examination(data, text_sources, evidence_by_ref, warnings)
        self._extract_investigations(data, text_sources, evidence_by_ref, warnings)
        self._extract_procedures(data, text_sources, evidence_by_ref, warnings)
        self._extract_medications(data, text_sources, evidence_by_ref, warnings)
        self._extract_allergies(data, text_sources, evidence_by_ref, warnings)
        self._extract_follow_up(data, text_sources, evidence_by_ref, warnings)

        # Determine missing and conflicting fields
        self._compute_missing_and_conflicts(data)

        data.source_references = sorted(source_refs)
        data.warnings = warnings

        # Determine overall status
        has_clinical_data = bool(
            data.diagnoses
            or data.medications
            or data.allergies
            or data.symptoms
            or data.examination_findings
            or data.investigations
            or data.procedures
            or data.follow_up
            or data.history
        )
        has_demographics_or_dates = (
            data.patient_demographics.name.status == "present"
            or data.patient_demographics.date_of_birth.status == "present"
            or data.patient_demographics.gender.status == "present"
            or data.encounter_dates.admission_date.status == "present"
            or data.encounter_dates.discharge_date.status == "present"
        )

        if data.conflicting_fields:
            status: NormalizationStatus = "partial"
        elif not has_clinical_data and not has_demographics_or_dates:
            status = "empty"
        elif data.missing_fields:
            status = "partial"
        else:
            status = "success"

        return NormalizationResult(
            encounter_id=context.encounter_id,
            status=status,
            data=data,
            provider=self.PROVIDER_NAME,
            model=self.MODEL_NAME,
            warnings=warnings,
            errors=errors,
        )

    # ------------------------------------------------------------------
    # Private extraction helpers
    # ------------------------------------------------------------------

    def _add_value(
        self,
        target: NormalizedValue,
        value: str,
        source_ref: str,
        raw_text: str,
        evidence_by_ref: dict[str, EvidenceSourceInfo] | None = None,
        status_override: FindingStatus | None = None,
    ) -> None:
        """Add a value to a NormalizedValue, tracking conflicts and evidence provenance.

        If the value is already present (same value from a previous source),
        the existing entry's evidence references are preserved and a new
        evidence reference is added for the current source. This ensures
        multiple sources contributing the same value all retain their
        evidence provenance.
        """
        if value in target.values:
            # Value already seen from a previous source - add evidence reference
            # for this additional source without duplicating the value
            evidence_ref = self._make_evidence_reference(source_ref, raw_text, evidence_by_ref)
            target.evidence_references.append(evidence_ref)
            return

        target.values.append(value)
        target.source_references.append(
            SourceReference(source_reference=source_ref, raw_text=raw_text[:200])
        )

        # Build evidence reference from evidence_by_ref if available
        evidence_ref = self._make_evidence_reference(source_ref, raw_text, evidence_by_ref)
        target.evidence_references.append(evidence_ref)

        if len(target.values) > 1:
            target.status = "conflicting"
            target.selected_value = None
        elif status_override is not None:
            target.status = status_override
            target.selected_value = value
        else:
            target.status = "present"
            target.selected_value = value

    def _make_evidence_reference(
        self,
        source_ref: str,
        raw_text: str,
        evidence_by_ref: dict[str, EvidenceSourceInfo] | None,
    ) -> EvidenceReference:
        """Create an EvidenceReference from source info and evidence_by_ref lookup.

        Falls back to evidence_source="native" when no evidence info is available
        for the given source reference. Never fabricates page numbers or OCR
        word references.
        """
        ev_info = evidence_by_ref.get(source_ref) if evidence_by_ref else None

        if ev_info is not None:
            return EvidenceReference(
                evidence_source=ev_info.evidence_source,
                source_reference=ev_info.source_reference,
                supporting_text=raw_text[:200],
                extraction_method=(
                    "tesseract" if ev_info.evidence_source == "ocr" else "pypdf"
                ),
                page_number=ev_info.page_number,
                ocr_word_ids=ev_info.ocr_word_ids,
                confidence_metadata=None,
                upload_id=None,  # Set by caller if upload_id is known
            )

        # Fallback: minimal evidence reference with unknown source
        # Never fabricate a source type when provenance cannot be determined.
        return EvidenceReference(
            evidence_source="unknown",
            source_reference=source_ref,
            supporting_text=raw_text[:200],
            extraction_method="unknown",
            page_number=None,
            ocr_word_ids=None,
            confidence_metadata=None,
            upload_id=None,
        )

    def _extract_demographics(
        self, data: NormalizedClinicalData, sources: list[tuple[str, str]],
        evidence_by_ref: dict[str, EvidenceSourceInfo] | None, warnings: list[str]
    ) -> None:
        demo = data.patient_demographics

        for source_ref, text in sources:
            # DOB
            m = self._PATTERNS["dob"].search(text)
            if m:
                self._add_value(demo.date_of_birth, m.group(1), source_ref, text, evidence_by_ref)

            # MRN
            m = self._PATTERNS["mrn"].search(text)
            if m:
                self._add_value(demo.medical_record_number, m.group(1), source_ref, text, evidence_by_ref)

            # Gender
            if self._PATTERNS["gender_male"].search(text):
                self._add_value(demo.gender, "male", source_ref, text, evidence_by_ref)
            elif self._PATTERNS["gender_female"].search(text):
                self._add_value(demo.gender, "female", source_ref, text, evidence_by_ref)

    def _extract_encounter_dates(
        self, data: NormalizedClinicalData, sources: list[tuple[str, str]],
        evidence_by_ref: dict[str, EvidenceSourceInfo] | None, warnings: list[str]
    ) -> None:
        dates = data.encounter_dates

        for source_ref, text in sources:
            m = self._PATTERNS["admission_date"].search(text)
            if m:
                self._add_value(dates.admission_date, m.group(1), source_ref, text, evidence_by_ref)

            m = self._PATTERNS["discharge_date"].search(text)
            if m:
                self._add_value(dates.discharge_date, m.group(1), source_ref, text, evidence_by_ref)

    def _extract_diagnoses(
        self, data: NormalizedClinicalData, sources: list[tuple[str, str]],
        evidence_by_ref: dict[str, EvidenceSourceInfo] | None, warnings: list[str]
    ) -> None:
        for source_ref, text in sources:
            m = self._PATTERNS["diagnosis"].search(text)
            if m:
                ev_ref = self._make_evidence_reference(source_ref, text, evidence_by_ref)
                dx = Diagnosis(
                    name=NormalizedValue(
                        status="present",
                        values=[m.group(1).strip()],
                        selected_value=m.group(1).strip(),
                        source_references=[
                            SourceReference(source_reference=source_ref, raw_text=text[:200])
                        ],
                        evidence_references=[ev_ref],
                    ),
                    status="present",
                )
                data.diagnoses.append(dx)

    def _extract_history(
        self, data: NormalizedClinicalData, sources: list[tuple[str, str]],
        evidence_by_ref: dict[str, EvidenceSourceInfo] | None, warnings: list[str]
    ) -> None:
        for source_ref, text in sources:
            # Simple heuristic: look for history-related keywords
            for keyword in ["history", "past medical", "pmh", "family history"]:
                if keyword.lower() in text.lower():
                    ev_ref = self._make_evidence_reference(source_ref, text, evidence_by_ref)
                    entry = HistoryEntry(
                        category=keyword,
                        text=NormalizedValue(
                            status="present",
                            values=[text[:200]],
                            selected_value=text[:200],
                            source_references=[
                                SourceReference(source_reference=source_ref, raw_text=text[:200])
                            ],
                            evidence_references=[ev_ref],
                        ),
                    )
                    data.history.append(entry)
                    break

    def _extract_symptoms(
        self, data: NormalizedClinicalData, sources: list[tuple[str, str]],
        evidence_by_ref: dict[str, EvidenceSourceInfo] | None, warnings: list[str]
    ) -> None:
        for source_ref, text in sources:
            m = self._PATTERNS["symptom"].search(text)
            if m:
                ev_ref = self._make_evidence_reference(source_ref, text, evidence_by_ref)
                sym = Symptom(
                    name=NormalizedValue(
                        status="present",
                        values=[m.group(1).strip()],
                        selected_value=m.group(1).strip(),
                        source_references=[
                            SourceReference(source_reference=source_ref, raw_text=text[:200])
                        ],
                        evidence_references=[ev_ref],
                    ),
                )
                data.symptoms.append(sym)

    def _extract_examination(
        self, data: NormalizedClinicalData, sources: list[tuple[str, str]],
        evidence_by_ref: dict[str, EvidenceSourceInfo] | None, warnings: list[str]
    ) -> None:
        for source_ref, text in sources:
            for system in ["cardiovascular", "respiratory", "abdominal", "neurological"]:
                if system in text.lower():
                    ev_ref = self._make_evidence_reference(source_ref, text, evidence_by_ref)
                    finding = ExaminationFinding(
                        system=system,
                        finding=NormalizedValue(
                            status="present",
                            values=[text[:200]],
                            selected_value=text[:200],
                            source_references=[
                                SourceReference(source_reference=source_ref, raw_text=text[:200])
                            ],
                            evidence_references=[ev_ref],
                        ),
                        status="present",
                    )
                    data.examination_findings.append(finding)

    def _extract_investigations(
        self, data: NormalizedClinicalData, sources: list[tuple[str, str]],
        evidence_by_ref: dict[str, EvidenceSourceInfo] | None, warnings: list[str]
    ) -> None:
        for source_ref, text in sources:
            for keyword in ["lab", "blood", "x-ray", "ct scan", "mri", "ultrasound"]:
                if keyword in text.lower():
                    ev_ref = self._make_evidence_reference(source_ref, text, evidence_by_ref)
                    inv = Investigation(
                        name=NormalizedValue(
                            status="present",
                            values=[keyword],
                            selected_value=keyword,
                            source_references=[
                                SourceReference(source_reference=source_ref, raw_text=text[:200])
                            ],
                            evidence_references=[ev_ref],
                        ),
                        status="present",
                    )
                    data.investigations.append(inv)

    def _extract_procedures(
        self, data: NormalizedClinicalData, sources: list[tuple[str, str]],
        evidence_by_ref: dict[str, EvidenceSourceInfo] | None, warnings: list[str]
    ) -> None:
        for source_ref, text in sources:
            for keyword in ["surgery", "procedure", "operation", "biopsy"]:
                if keyword in text.lower():
                    ev_ref = self._make_evidence_reference(source_ref, text, evidence_by_ref)
                    proc = Procedure(
                        name=NormalizedValue(
                            status="present",
                            values=[keyword],
                            selected_value=keyword,
                            source_references=[
                                SourceReference(source_reference=source_ref, raw_text=text[:200])
                            ],
                            evidence_references=[ev_ref],
                        ),
                        status="present",
                    )
                    data.procedures.append(proc)

    def _extract_medications(
        self, data: NormalizedClinicalData, sources: list[tuple[str, str]],
        evidence_by_ref: dict[str, EvidenceSourceInfo] | None, warnings: list[str]
    ) -> None:
        for source_ref, text in sources:
            m = self._PATTERNS["medication"].search(text)
            if m:
                ev_ref = self._make_evidence_reference(source_ref, text, evidence_by_ref)
                med = Medication(
                    name=NormalizedValue(
                        status="present",
                        values=[m.group(1).strip()],
                        selected_value=m.group(1).strip(),
                        source_references=[
                            SourceReference(source_reference=source_ref, raw_text=text[:200])
                        ],
                        evidence_references=[ev_ref],
                    ),
                    status="present",
                )
                data.medications.append(med)

    def _extract_allergies(
        self, data: NormalizedClinicalData, sources: list[tuple[str, str]],
        evidence_by_ref: dict[str, EvidenceSourceInfo] | None, warnings: list[str]
    ) -> None:
        for source_ref, text in sources:
            m = self._PATTERNS["allergy"].search(text)
            if m:
                ev_ref = self._make_evidence_reference(source_ref, text, evidence_by_ref)
                allergy = Allergy(
                    allergen=NormalizedValue(
                        status="present",
                        values=[m.group(1).strip()],
                        selected_value=m.group(1).strip(),
                        source_references=[
                            SourceReference(source_reference=source_ref, raw_text=text[:200])
                        ],
                        evidence_references=[ev_ref],
                    ),
                    status="present",
                )
                data.allergies.append(allergy)

    def _extract_follow_up(
        self, data: NormalizedClinicalData, sources: list[tuple[str, str]],
        evidence_by_ref: dict[str, EvidenceSourceInfo] | None, warnings: list[str]
    ) -> None:
        for source_ref, text in sources:
            m = self._PATTERNS["follow_up"].search(text)
            if m:
                ev_ref = self._make_evidence_reference(source_ref, text, evidence_by_ref)
                fu = FollowUpInstruction(
                    text=NormalizedValue(
                        status="present",
                        values=[m.group(1).strip()],
                        selected_value=m.group(1).strip(),
                        source_references=[
                            SourceReference(source_reference=source_ref, raw_text=text[:200])
                        ],
                        evidence_references=[ev_ref],
                    ),
                )
                data.follow_up.append(fu)

    def _compute_missing_and_conflicts(self, data: NormalizedClinicalData) -> None:
        """Identify missing and conflicting fields for reporting."""
        # Check demographics
        if data.patient_demographics.name.status == "unknown":
            data.missing_fields.append("patient_demographics.name")
        if data.patient_demographics.date_of_birth.status == "unknown":
            data.missing_fields.append("patient_demographics.date_of_birth")
        if data.patient_demographics.gender.status == "unknown":
            data.missing_fields.append("patient_demographics.gender")
        if data.patient_demographics.medical_record_number.status == "unknown":
            data.missing_fields.append("patient_demographics.medical_record_number")

        # Check encounter dates
        if data.encounter_dates.admission_date.status == "unknown":
            data.missing_fields.append("encounter_dates.admission_date")
        if data.encounter_dates.discharge_date.status == "unknown":
            data.missing_fields.append("encounter_dates.discharge_date")

        # Check for conflicting fields
        for field_name, nv in [
            ("patient_demographics.name", data.patient_demographics.name),
            ("patient_demographics.date_of_birth", data.patient_demographics.date_of_birth),
            ("patient_demographics.gender", data.patient_demographics.gender),
            ("patient_demographics.medical_record_number", data.patient_demographics.medical_record_number),
            ("encounter_dates.admission_date", data.encounter_dates.admission_date),
            ("encounter_dates.discharge_date", data.encounter_dates.discharge_date),
        ]:
            if nv.status == "conflicting":
                data.conflicting_fields.append(field_name)
