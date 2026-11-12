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
    EvidenceReference,
    ExaminationFinding,
    FindingStatus,
    FollowUpInstruction,
    HistoryEntry,
    Investigation,
    Medication,
    NegationStatus,
    NormalizationResult,
    NormalizedClinicalData,
    NormalizedValue,
    PatientDemographics,
    Procedure,
    SourceReference,
    Symptom,
    TemporalityStatus,
    ClinicalRelationship,
    RelationshipType,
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
        "diagnosis": re.compile(
            r"\b(?:diagnosis|diagnoses|diagnosed with|admitting diagnosis|patient presents with|patient suffers from|patient denies|patient\s+may\s+have|patient has(?! no)|patient\s+(?:\w+\s+)?(?:has|suffers from|is diagnosed with|denies|reports|complains of))\s*:?\s*([^\n.]+)",
            re.IGNORECASE,
        ),
        "medication": re.compile(
            r"\b(?:medication|medicine|prescribed|take|takes|patient takes|patient is on|on)\s*:?\s*([^\n.]+)",
            re.IGNORECASE,
        ),
        "allergy": re.compile(
            r"\b(?:(\w+)\s+allergy|allergic\s+to\s+(\w+)|no\s+(\w+)\s+allergy|allergy\s*:?\s*([^\n.]+))\s*:?\s*",
            re.IGNORECASE,
        ),
        "symptom": re.compile(
            r"\b(?:symptom|complains of|presents with|patient has|patient reports|patient complains of|patient's)\s*:?\s*([^\n.]+)",
            re.IGNORECASE,
        ),
        "follow_up": re.compile(r"\b(?:follow.?up|return|review)\s*:?\s*([^\n.]+)", re.IGNORECASE),
    }

    # Negation detection patterns - words that negate a clinical statement
    _NEGATION_PATTERNS = [
        r"\bno\s+",           # "no fever", "no pain"
        r"\bdenies?\s+",      # "denies fever", "deny chest pain"
        r"\bdenial\s+of\s+",  # "denial of fever"
        r"\bwithout\s+",      # "without fever", "without pain"
        r"\babsence\s+of\s+", # "absence of fever"
        r"\bnot\s+",          # "not fever", "not allergic"
        r"\bruling\s+out\s+", # "ruling out pneumonia"
        r"\brule\s+out\s+",   # "rule out pneumonia"
        r"\bnever\s+",        # "never had fever"
    ]

    # Temporality detection patterns - words that indicate when a condition exists
    _TEMPORALITY_PATTERNS = [
        (r"\bhistory\s+of\s+", "historical"),           # "history of diabetes"
        r"\bpast\s+",                # "past medical history"
        r"\bprevious\s+",            # "previous admission"
        r"\bprior\s+",               # "prior surgery"
        r"\bresolved\s+",            # "resolved pneumonia"
        r"\bno\s+longer\s+",         # "no longer has fever"
        r"\bformer\s+",              # "former smoker"
        r"\bwas\s+diagnosed\s+with\s+",  # "was diagnosed with pneumonia"
        r"\bhad\s+",                 # "had pneumonia"
        r"\bplanned\s+",             # "planned surgery"
        r"\bscheduled\s+",           # "scheduled for surgery"
        r"\bgoing\s+to\s+",          # "going to have surgery"
        r"\bwill\s+",                # "will start medication"
        r"\bcurrent\s+",             # "current medications"
        r"\bpresent\s+",             # "present complaint"
        r"\bongoing\s+",             # "ongoing treatment"
        r"\bactive\s+",              # "active infection"
    ]

    # Compiled temporality patterns: (pattern, temporality_status)
    _TEMPORALITY_PATTERNS = [
        (r"\bhistory\s+of\s+", "historical"),           # "history of diabetes"
        (r"\bpast\s+", "historical"),                   # "past medical history"
        (r"\bprevious\s+", "historical"),               # "previous admission"
        (r"\bprior\s+", "historical"),                  # "prior surgery"
        (r"\bresolved\w*", "resolved"),                  # "resolved pneumonia", "has resolved"
        (r"\bno\s+longer\s+", "resolved"),              # "no longer has fever"
        (r"\bformer\s+", "historical"),                 # "former smoker"
        (r"\bwas\s+diagnosed\s+with\s+", "historical"), # "was diagnosed with pneumonia"
        (r"\bhad\s+", "historical"),                    # "had pneumonia"
        (r"\bplanned\s+", "future"),                    # "planned surgery"
        (r"\bscheduled\s+", "future"),                  # "scheduled for surgery"
        (r"\bgoing\s+to\s+", "future"),                 # "going to have surgery"
        (r"\bwill\s+", "future"),                       # "will start medication"
        (r"\bcurrent\w*", "current"),                    # "current medications", "currently"
        (r"\bpresent\w*", "current"),                    # "present complaint", "presently"
        (r"\bactive\w*", "current"),                     # "active infection", "actively"
    ]

    # Compiled negation patterns
    _NEGATION_REGEXES = [re.compile(p, re.IGNORECASE) for p in _NEGATION_PATTERNS]

    # Patterns for extracting conditions mentioned with negation or
    # uncertainty cues without a "Diagnosis:"/"Symptom:" keyword prefix.
    # These capture phrases like "No fever", "Rule out infection",
    # "Possible pneumonia" that would otherwise be silently dropped.
    # Each entry is (regex_pattern, negation_status). More specific
    # patterns must come before more general ones to take precedence.
    # Rule-out language maps to "uncertain", NOT "negated".
    _NEGATION_EXTRACTION_PATTERNS = [
        # Explicit negation (negation="negated")
        (r"\bno\s+evidence\s+of\s+([a-zA-Z]+(?:\s+[a-zA-Z]+){0,3})(?:\.|,|\s+but\s|\s+however\s|$)", "negated"),
        (r"\bno\s+previous\s+evidence\s+of\s+([a-zA-Z]+(?:\s+[a-zA-Z]+){0,3})(?:\.|,|$)", "negated"),
        (r"\bno\s+history\s+of\s+([a-zA-Z]+(?:\s+[a-zA-Z]+){0,3})(?:\.|,|$)", "negated"),
        (r"\bno\s+([a-zA-Z]+(?:\s+[a-zA-Z]+){0,3})(?:\.|,|\s+but\s|\s+however\s|$)", "negated"),
        (r"\bwithout\s+([a-zA-Z]+(?:\s+[a-zA-Z]+){0,3})(?:\.|,|$)", "negated"),
        (r"\babsence\s+of\s+([a-zA-Z]+(?:\s+[a-zA-Z]+){0,3})(?:\.|,|$)", "negated"),
        (r"\bnot\s+([a-zA-Z]+(?:\s+[a-zA-Z]+){0,3})(?:\.|,|$)", "negated"),
        # Uncertainty / rule-out (NOT equivalent to explicit negation)
        (r"\brule\s+out\s+([a-zA-Z]+(?:\s+[a-zA-Z]+){0,3})(?:\.|,|$)", "uncertain"),
        (r"\bpossible\s+([a-zA-Z]+(?:\s+[a-zA-Z]+){0,3})(?:\.|,|$)", "uncertain"),
        (r"\bsuspected\s+([a-zA-Z]+(?:\s+[a-zA-Z]+){0,3})(?:\.|,|$)", "uncertain"),
        (r"\bmight\s+([a-zA-Z]+(?:\s+[a-zA-Z]+){0,3})(?:\.|,|$)", "uncertain"),
        (r"\bcould\s+([a-zA-Z]+(?:\s+[a-zA-Z]+){0,3})(?:\.|,|$)", "uncertain"),
    ]

    # Compiled negation/uncertainty extraction patterns
    _NEGATION_EXTRACTION_REGEXES = [
        (re.compile(p, re.IGNORECASE), ns) for p, ns in _NEGATION_EXTRACTION_PATTERNS
    ]

    # Terms that are not clinical conditions and must not be extracted
    # even when preceded by a negation/uncertainty cue (e.g. "no clinical
    # information", "no change", "no problem").
    _NEGATION_NON_CONDITIONS = {
        "change", "changes", "problem", "problems", "issue", "issues",
        "concern", "concerns", "finding", "findings", "abnormality",
        "abnormalities", "symptom", "symptoms", "sign", "signs",
        "complaint", "complaints", "information", "detail", "details",
        "evidence", "history", "clinical information",
    }

    # Temporal cue extraction patterns - extract conditions mentioned with
    # temporal cues (active, previous, had, resolved, present) even without
    # a "Diagnosis:"/"Symptom:" keyword prefix.
    # Each entry is (regex_pattern, temporality_status). More specific
    # patterns must come before more general ones.
    _TEMPORAL_EXTRACTION_PATTERNS = [
        # Resolved (most specific first, so resolved beats historical)
        (r"\b([a-zA-Z]+)\s*,\s*now\s+resolved\b", "resolved"),
        (r"\b([a-zA-Z]+)\s+has\s+resolved\b", "resolved"),
        (r"\b([a-zA-Z]+)\s+is\s+resolved\b", "resolved"),
        # Current
        (r"\b([a-zA-Z]+)\s+is\s+present\b", "current"),
        (r"\bactive\s+([a-zA-Z]+)(?:\s|$|,|\.)", "current"),
        # Historical
        (r"\bprevious\s+([a-zA-Z]+)(?:\s|$|,|\.)", "historical"),
        (r"\bhad\s+([a-zA-Z]+)(?:\s|$|,|\.)", "historical"),
    ]

    # Compiled temporal extraction patterns
    _TEMPORAL_EXTRACTION_REGEXES = [
        (re.compile(p, re.IGNORECASE), ts) for p, ts in _TEMPORAL_EXTRACTION_PATTERNS
    ]

    # Compiled temporality patterns
    _TEMPORALITY_REGEXES = [(re.compile(p, re.IGNORECASE), t) for p, t in _TEMPORALITY_PATTERNS]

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
        self._extract_allergies(data, text_sources, evidence_by_ref, warnings)
        self._extract_diagnoses(data, text_sources, evidence_by_ref, warnings)
        self._extract_history(data, text_sources, evidence_by_ref, warnings)
        self._extract_symptoms(data, text_sources, evidence_by_ref, warnings)
        self._extract_examination(data, text_sources, evidence_by_ref, warnings)
        self._extract_investigations(data, text_sources, evidence_by_ref, warnings)
        self._extract_procedures(data, text_sources, evidence_by_ref, warnings)
        self._extract_medications(data, text_sources, evidence_by_ref, warnings)
        self._extract_follow_up(data, text_sources, evidence_by_ref, warnings)
        self._extract_negation_indicated_conditions(data, text_sources, evidence_by_ref, warnings)
        self._extract_temporal_indicated_conditions(data, text_sources, evidence_by_ref, warnings)

        # Determine missing and conflicting fields
        self._compute_missing_and_conflicts(data)

        # Detect clinical relationships
        self._detect_relationships(data)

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
        negation: NegationStatus | None = None,
        temporality: TemporalityStatus | None = None,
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

        # Apply negation and temporality if provided
        if negation is not None:
            target.negation = negation
        if temporality is not None:
            target.temporality = temporality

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

    # ------------------------------------------------------------------
    # Negation and temporality detection helpers
    # ------------------------------------------------------------------

    def _detect_negation(self, text: str, match: re.Match[str]) -> NegationStatus:
        """Detect if a matched value is negated in the source text.

        Looks for negation words (no, denies, without, absence of, not, etc.)
        before or within the matched text. Returns 'negated' if a
        negation word is found within 40 characters before the match,
        'uncertain' if uncertainty words are found, otherwise 'affirmed'.
        """
        match_start = match.start()
        # Check text before the match for negation words
        before_text = text[max(0, match_start - 40):match_start]

        for pat in self._NEGATION_REGEXES:
            if pat.search(before_text):
                return "negated"

        # Also check the full match and captured group for negation words
        full_match = match.group(0)
        captured = match.group(0)
        if match.lastindex:
            try:
                group_one = match.group(1)
                if group_one is not None:
                    captured = group_one
            except IndexError:
                pass
        negation_start_patterns = [
            r"\bno\s+",
            r"\bnot\s+",
            r"\bdenies?\s+",
        ]
        for pat in negation_start_patterns:
            if re.search(pat, full_match, re.IGNORECASE) or re.search(pat, captured, re.IGNORECASE):
                return "negated"

        # Check for uncertainty
        uncertainty_patterns = [
            r"\bpossible\s+",
            r"\bmight\s+",
            r"\bcould\s+",
            r"\bsuggestive\s+of\s+",
            r"\bsuspected\s+",
            r"\bmay\s+have\s+",
        ]
        for up in uncertainty_patterns:
            if re.search(up, before_text, re.IGNORECASE) or re.search(up, full_match, re.IGNORECASE) or re.search(up, captured, re.IGNORECASE):
                return "uncertain"

        return "affirmed"

    def _detect_temporality(self, text: str, match: re.Match[str]) -> TemporalityStatus:
        """Detect the temporality of a matched value in the source text.

        Looks for temporal words (history of, past, previous, resolved,
        planned, scheduled) within a window before or within the matched text.
        Returns the appropriate temporality status.
        """
        match_start = match.start()
        before_text = text[max(0, match_start - 60):match_start]

        for pattern, temporality in self._TEMPORALITY_REGEXES:
            if pattern.search(before_text):
                return temporality

        # Also check the full match and captured group for temporal indicators
        full_match = match.group(0)
        captured = match.group(0)
        if match.lastindex:
            try:
                group_one = match.group(1)
                if group_one is not None:
                    captured = group_one
            except IndexError:
                pass
        for pattern, temporality in self._TEMPORALITY_REGEXES:
            if pattern.search(full_match) or pattern.search(captured):
                return temporality

        return "unknown"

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

    # ------------------------------------------------------------------
    # Extraction methods
    # ------------------------------------------------------------------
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

    def _split_conditions(self, text: str) -> list[str]:
        """Split a captured condition string into individual conditions.

        Splits on clear list delimiters (', ' and ' and ') while preserving
        compound clinical terms that do not contain these delimiters.
        Returns non-empty, stripped condition strings.

        Args:
            text: The captured condition text (e.g. 'diabetes and hypertension').

        Returns:
            List of condition strings.
        """
        parts = re.split(r"\s*,\s*|\s+and\s+", text, flags=re.IGNORECASE)
        return [p.strip() for p in parts if p.strip()]

    def _extract_diagnoses(
        self, data: NormalizedClinicalData, sources: list[tuple[str, str]],
        evidence_by_ref: dict[str, EvidenceSourceInfo] | None, warnings: list[str]
    ) -> None:
        for source_ref, text in sources:
            for m in self._PATTERNS["diagnosis"].finditer(text):
                negation = self._detect_negation(text, m)
                temporality = self._detect_temporality(text, m)
                ev_ref = self._make_evidence_reference(source_ref, text, evidence_by_ref)
                captured = m.group(1).strip()
                for condition in self._split_conditions(captured):
                    dx = Diagnosis(
                        name=NormalizedValue(
                            status="present",
                            values=[condition],
                            selected_value=condition,
                            source_references=[
                                SourceReference(source_reference=source_ref, raw_text=text[:200])
                            ],
                            evidence_references=[ev_ref],
                            negation=negation,
                            temporality=temporality,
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
                    # Detect negation using the keyword position as the match anchor.
                    kw_match = re.search(re.escape(keyword), text, re.IGNORECASE)
                    negation = self._detect_negation(text, kw_match) if kw_match else "unknown"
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
                            negation=negation,
                            temporality="historical",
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
                negation = self._detect_negation(text, m)
                temporality = self._detect_temporality(text, m)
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
                        negation=negation,
                        temporality=temporality,
                    ),
                )
                data.symptoms.append(sym)

    def _extract_examination(
        self, data: NormalizedClinicalData, sources: list[tuple[str, str]],
        evidence_by_ref: dict[str, EvidenceSourceInfo] | None, warnings: list[str]
    ) -> None:
        for source_ref, text in sources:
            for system in ["cardiovascular", "respiratory", "abdominal", "neurological"]:
                m = re.search(system, text, re.IGNORECASE)
                if m:
                    negation = self._detect_negation(text, m)
                    temporality = self._detect_temporality(text, m)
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
                            negation=negation,
                            temporality=temporality,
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
                m = re.search(keyword, text, re.IGNORECASE)
                if m:
                    ev_ref = self._make_evidence_reference(source_ref, text, evidence_by_ref)
                    negation = self._detect_negation(text, m)
                    temporality = self._detect_temporality(text, m)
                    inv = Investigation(
                        name=NormalizedValue(
                            status="present",
                            values=[keyword],
                            selected_value=keyword,
                            source_references=[
                                SourceReference(source_reference=source_ref, raw_text=text[:200])
                            ],
                            evidence_references=[ev_ref],
                            negation=negation,
                            temporality=temporality,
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
                m = re.search(keyword, text, re.IGNORECASE)
                if m:
                    ev_ref = self._make_evidence_reference(source_ref, text, evidence_by_ref)
                    negation = self._detect_negation(text, m)
                    temporality = self._detect_temporality(text, m)
                    proc = Procedure(
                        name=NormalizedValue(
                            status="present",
                            values=[keyword],
                            selected_value=keyword,
                            source_references=[
                                SourceReference(source_reference=source_ref, raw_text=text[:200])
                            ],
                            evidence_references=[ev_ref],
                            negation=negation,
                            temporality=temporality,
                        ),
                        status="present",
                    )
                    data.procedures.append(proc)

    def _extract_allergies(
        self, data: NormalizedClinicalData, sources: list[tuple[str, str]],
        evidence_by_ref: dict[str, EvidenceSourceInfo] | None, warnings: list[str]
    ) -> None:
        for source_ref, text in sources:
            for m in self._PATTERNS["allergy"].finditer(text):
                if m:
                    # Allergy name is in group 1, 2, 3, or 4 depending on pattern matched
                    allergy_name = m.group(1) or m.group(2) or m.group(3) or m.group(4)
                    if not allergy_name:
                        continue
                    ev_ref = self._make_evidence_reference(source_ref, text, evidence_by_ref)
                    negation = self._detect_negation(text, m)
                    temporality = self._detect_temporality(text, m)
                    allergy = Allergy(
                        allergen=NormalizedValue(
                            status="present",
                            values=[allergy_name.strip()],
                            selected_value=allergy_name.strip(),
                            source_references=[
                                SourceReference(source_reference=source_ref, raw_text=text[:200])
                            ],
                            evidence_references=[ev_ref],
                            negation=negation,
                            temporality=temporality,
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
                negation = self._detect_negation(text, m)
                temporality = self._detect_temporality(text, m)
                fu = FollowUpInstruction(
                    text=NormalizedValue(
                        status="present",
                        values=[m.group(1).strip()],
                        selected_value=m.group(1).strip(),
                        source_references=[
                            SourceReference(source_reference=source_ref, raw_text=text[:200])
                        ],
                        evidence_references=[ev_ref],
                        negation=negation,
                        temporality=temporality,
                    ),
                )
                data.follow_up.append(fu)

    def _extract_allergies(
        self, data: NormalizedClinicalData, sources: list[tuple[str, str]],
        evidence_by_ref: dict[str, EvidenceSourceInfo] | None, warnings: list[str]
    ) -> None:
        for source_ref, text in sources:
            for m in self._PATTERNS["allergy"].finditer(text):
                if m:
                    # Allergy name is in group 1, 2, 3, or 4 depending on pattern matched
                    allergy_name = m.group(1) or m.group(2) or m.group(3) or m.group(4)
                    if not allergy_name:
                        continue
                    ev_ref = self._make_evidence_reference(source_ref, text, evidence_by_ref)
                    negation = self._detect_negation(text, m)
                    temporality = self._detect_temporality(text, m)
                    allergy = Allergy(
                        allergen=NormalizedValue(
                            status="present",
                            values=[allergy_name.strip()],
                            selected_value=allergy_name.strip(),
                            source_references=[
                                SourceReference(source_reference=source_ref, raw_text=text[:200])
                            ],
                            evidence_references=[ev_ref],
                            negation=negation,
                            temporality=temporality,
                        ),
                        status="present",
                    )
                    data.allergies.append(allergy)

    def _extract_medications(
        self, data: NormalizedClinicalData, sources: list[tuple[str, str]],
        evidence_by_ref: dict[str, EvidenceSourceInfo] | None, warnings: list[str]
    ) -> None:
        for source_ref, text in sources:
            for m in self._PATTERNS["medication"].finditer(text):
                ev_ref = self._make_evidence_reference(source_ref, text, evidence_by_ref)
                negation = self._detect_negation(text, m)
                temporality = self._detect_temporality(text, m)
                med = Medication(
                    name=NormalizedValue(
                        status="present",
                        values=[m.group(1).strip()],
                        selected_value=m.group(1).strip(),
                        source_references=[
                            SourceReference(source_reference=source_ref, raw_text=text[:200])
                        ],
                        evidence_references=[ev_ref],
                        negation=negation,
                        temporality=temporality,
                    ),
                    status="present",
                )
                data.medications.append(med)

    def _extract_negation_indicated_conditions(
        self, data: NormalizedClinicalData, sources: list[tuple[str, str]],
        evidence_by_ref: dict[str, EvidenceSourceInfo] | None, warnings: list[str]
    ) -> None:
        """Extract conditions mentioned with negation or uncertainty cues
        even when no "Diagnosis:"/"Symptom:" keyword is present.

        These are phrases like "No fever", "Rule out infection",
        "Possible pneumonia" that would otherwise be silently dropped.
        Explicit negation is distinguished from uncertainty/rule-out:
        rule-out language maps to "uncertain", NOT "negated".
        """
        for source_ref, text in sources:
            collected: list[tuple[int, int, str, str]] = []
            for regex, negation_status in self._NEGATION_EXTRACTION_REGEXES:
                for m in regex.finditer(text):
                    condition = m.group(1).strip()
                    # Skip non-condition terms (e.g. "no clinical information",
                    # "no change", "no problem").
                    if condition.lower() in self._NEGATION_NON_CONDITIONS:
                        continue
                    full_start, full_end = m.start(), m.end()
                    cond_start, cond_end = m.start(1), m.end(1)
                    # Skip spans overlapping an already-collected match so
                    # more specific patterns (processed first) take precedence.
                    if any(not (cond_end <= s or cond_start >= e) for s, e, _, _ in collected):
                        continue
                    collected.append((full_start, full_end, condition, negation_status))

            for full_start, full_end, condition, negation_status in collected:
                negation = negation_status
                # Detect temporality from the match text itself (e.g. "history
                # of" in "no history of diabetes") rather than from unrelated
                # prior clauses that may refer to a different finding.
                match_text = text[full_start:full_end]
                temporality = "unknown"
                for pattern, temp_status in self._TEMPORALITY_REGEXES:
                    if pattern.search(match_text):
                        temporality = temp_status
                        break
                ev_ref = self._make_evidence_reference(source_ref, text, evidence_by_ref)
                dx = Diagnosis(
                    name=NormalizedValue(
                        status="present",
                        values=[condition],
                        selected_value=condition,
                        source_references=[
                            SourceReference(source_reference=source_ref, raw_text=text[:200])
                        ],
                        evidence_references=[ev_ref],
                        negation=negation,
                        temporality=temporality,
                    ),
                    status="present",
                )
                data.diagnoses.append(dx)

    def _extract_temporal_indicated_conditions(
        self, data: NormalizedClinicalData, sources: list[tuple[str, str]],
        evidence_by_ref: dict[str, EvidenceSourceInfo] | None, warnings: list[str]
    ) -> None:
        """Extract conditions mentioned with temporal cues (active, previous,
        had, resolved, present) even without a "Diagnosis:"/"Symptom:" keyword
        prefix.

        Skips any condition already extracted by keyword-based paths to avoid
        duplication.
        """
        # Build a set of (selected_value, source_ref) already extracted as
        # diagnoses, to avoid duplicating keyword-based extraction.
        existing_dx: set[tuple[str, str]] = set()
        for dx in data.diagnoses:
            for sr in dx.name.source_references:
                existing_dx.add((dx.name.selected_value, sr.source_reference))

        for source_ref, text in sources:
            collected: list[tuple[int, int, str, str]] = []
            for regex, temporality_status in self._TEMPORAL_EXTRACTION_REGEXES:
                for m in regex.finditer(text):
                    condition = m.group(1).strip().lower()
                    # Skip non-condition terms.
                    if condition.lower() in self._NEGATION_NON_CONDITIONS:
                        continue
                    full_start, full_end = m.start(), m.end()
                    cond_start, cond_end = m.start(1), m.end(1)
                    # Skip spans overlapping an already-collected match.
                    if any(not (cond_end <= s or cond_start >= e) for s, e, _, _ in collected):
                        continue
                    collected.append((full_start, full_end, condition, temporality_status))

            for full_start, full_end, condition, temporality_status in collected:
                # Skip if already extracted by keyword-based path.
                already = any(
                    condition == ev and source_ref == sr
                    for ev, sr in existing_dx
                )
                if already:
                    continue
                ev_ref = self._make_evidence_reference(source_ref, text, evidence_by_ref)
                dx = Diagnosis(
                    name=NormalizedValue(
                        status="present",
                        values=[condition],
                        selected_value=condition,
                        source_references=[
                            SourceReference(source_reference=source_ref, raw_text=text[:200])
                        ],
                        evidence_references=[ev_ref],
                        negation="affirmed",
                        temporality=temporality_status,
                    ),
                    status="present",
                )
                data.diagnoses.append(dx)
                existing_dx.add((condition, source_ref))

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

    # ------------------------------------------------------------------
    # Relationship detection
    # ------------------------------------------------------------------

    def _detect_relationships(self, data: NormalizedClinicalData) -> None:
        """Detect clinical relationships between extracted entities.

        Detects relationships between:
        - Symptoms and diagnoses (symptom_of)
        - Medications and diagnoses (medication_for)
        - Procedures and diagnoses (procedure_for)

        Relationships are added to the source NormalizedValue's
        relationships list.
        """
        # Build lookup of diagnosis names by source reference
        diagnosis_map: dict[str, str] = {}  # source_reference -> diagnosis name
        for dx in data.diagnoses:
            if dx.name.status == "present" and dx.name.selected_value:
                for sr in dx.name.source_references:
                    diagnosis_map[sr.source_reference] = dx.name.selected_value

        # Symptom → Diagnosis relationships
        for symptom in data.symptoms:
            if symptom.name.status != "present" or not symptom.name.selected_value:
                continue
            symptom_text = symptom.name.selected_value
            symptom_refs = [sr.source_reference for sr in symptom.name.source_references]
            for sr in symptom_refs:
                if sr in diagnosis_map:
                    rel = ClinicalRelationship(
                        source_entity=symptom_text,
                        source_field="symptoms[].name",
                        target_entity=dx_name if (dx_name := diagnosis_map[sr]) else "",
                        target_field="diagnoses[].name",
                        relationship_type="symptom_of",
                        source_reference=sr,
                    )
                    symptom.name.relationships.append(rel)

        # Medication → Diagnosis relationships
        for med in data.medications:
            if med.name.status != "present" or not med.name.selected_value:
                continue
            med_text = med.name.selected_value
            med_refs = [sr.source_reference for sr in med.name.source_references]
            for sr in med_refs:
                if sr in diagnosis_map:
                    rel = ClinicalRelationship(
                        source_entity=med_text,
                        source_field="medications[].name",
                        target_entity=diagnosis_map[sr],
                        target_field="diagnoses[].name",
                        relationship_type="medication_for",
                        source_reference=sr,
                    )
                    med.name.relationships.append(rel)
