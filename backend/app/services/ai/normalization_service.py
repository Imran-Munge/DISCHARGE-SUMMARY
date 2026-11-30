from __future__ import annotations

import re
from abc import ABC, abstractmethod
from datetime import date, datetime
from uuid import UUID

from app.services.ai.contracts import EncounterContext, EvidenceSourceInfo
from app.services.ai.extraction_schema import DischargeSummaryExtraction, ExtractedField, MedicationRow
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
        "dob": re.compile(
            r"\b(?:DOB|date of birth)\s*:?\s*"
            r"(\d{1,2}[/-]\d{1,2}[/-]\d{4}|\d{1,2}\s+[A-Za-z]+\s+\d{4})\b",
            re.IGNORECASE,
        ),
        "admission_date": re.compile(
            r"\b(?:admission\s+date|admission|admitted(?:\s+on)?)\s*:?\s*"
            r"(\d{1,2}[/-]\d{1,2}[/-]\d{4}|\d{1,2}\s+[A-Za-z]+\s+\d{4})"
            r"(?:[,\s]+(?:at\s+)?\d{1,2}:\d{2}(?:\s*[AP]M)?)?\b",
            re.IGNORECASE,
        ),
        "discharge_date": re.compile(
            r"\b(?:discharge\s+date|discharge|discharged(?:\s+on)?)\s*:?\s*"
            r"(\d{1,2}[/-]\d{1,2}[/-]\d{4}|\d{1,2}\s+[A-Za-z]+\s+\d{4})"
            r"(?:[,\s]+(?:at\s+)?\d{1,2}:\d{2}(?:\s*[AP]M)?)?\b",
            re.IGNORECASE,
        ),
        "mrn": re.compile(r"\b(?:MRN|medical record number)\s*:?\s*([A-Z0-9-]+)\b", re.IGNORECASE),
        "gender_male": re.compile(r"\b(?:male|man)\b", re.IGNORECASE),
        "gender_female": re.compile(r"\b(?:female|woman)\b", re.IGNORECASE),
        "age_years": re.compile(
            r"\b(?:age)\s*:?\s*(\d{1,3})\s*(?:years?|yrs?)\b",
            re.IGNORECASE,
        ),
        "age_hyphenated": re.compile(
            r"\b(\d{1,3})\s*[- ](?:year[- ]old|yr[- ]old)\b",
            re.IGNORECASE,
        ),
        "age_months": re.compile(
            r"\b(?:age)\s*:?\s*(\d{1,3})\s*(?:months?|mos?)\b",
            re.IGNORECASE,
        ),
        "age_days": re.compile(
            r"\b(?:age)\s*:?\s*(\d{1,3})\s*(?:days?)\b",
            re.IGNORECASE,
        ),
        "ipd_number": re.compile(
            r"\b(?:IPD\s*(?:No|Number|number)|inpatient\s*(?:No|Number|number)|admission\s*(?:No|Number|number))\s*:?\s*"
            r"([A-Z0-9][A-Z0-9/\-]*[A-Z0-9]|[A-Z0-9])\b",
            re.IGNORECASE,
        ),
        "diagnosis": re.compile(
            r"\b(?:diagnosis|diagnoses|diagnosed with|admitting diagnosis|patient presents with|patient suffers from|patient denies|patient\s+may\s+have|patient has(?! no)|patient\s+(?:\w+\s+)?(?:has|suffers from|is diagnosed with|denies|reports|complains of))\s*:?\s*([^\n.]+)",
            re.IGNORECASE,
        ),
        "medication": re.compile(
            r"\b(?P<trigger>medication|medicine|prescribed|patient\s+takes|patient\s+is\s+on|takes|take)\b(?P<sep>[ \t]*:[ \t]*|[ \t]+)(?P<value>[^\n.]+)",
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
        "follow_up": re.compile(
            r"\b(?:follow[\s-]?up|return)\s*:\s*([^\n.]+)",
            re.IGNORECASE,
        ),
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
                    text_sources.append((source_ref, self._clinical_text(page_text)))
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

        mapped_diagnosis_refs: set[str] = set()
        mapped_medication_refs: set[str] = set()
        mapped_investigation_refs: set[str] = set()
        mapped_follow_up_refs: set[str] = set()
        for upload_id, extraction in context.mapped_document_extractions.items():
            page_refs = {
                source_ref
                for source_ref, _ in context.document_page_sources.get(upload_id, [])
            }
            diagnosis_field = extraction.page1.clinical_summary.diagnosis
            if diagnosis_field.status != "missing":
                mapped_diagnosis_refs.update(page_refs)
            if extraction.page1.clinical_summary.investigation.status != "missing":
                mapped_investigation_refs.update(page_refs)
            if (
                extraction.page1.clinical_summary.treatment_given
                or extraction.page2.treatment_advised
            ):
                mapped_medication_refs.update(page_refs)
            if extraction.page2.advice_on_follow_up.status != "missing":
                mapped_follow_up_refs.update(page_refs)

        diagnosis_sources = [
            source for source in text_sources if source[0] not in mapped_diagnosis_refs
        ]
        medication_sources = [
            source for source in text_sources if source[0] not in mapped_medication_refs
        ]
        investigation_sources = [
            source for source in text_sources
            if source[0] not in mapped_investigation_refs
        ]
        follow_up_sources = [
            source for source in text_sources
            if source[0] not in mapped_follow_up_refs
        ]

        # If there are audio artifacts without successful transcripts, note missing text
        if audio_upload_ids and not context.transcript_sources:
            warnings.append("No transcribed text available for audio artifacts")

        # Extract demographics from all sources
        self._extract_demographics(data, text_sources, evidence_by_ref, warnings)
        self._extract_encounter_dates(data, text_sources, evidence_by_ref, warnings)
        # Age calculation needs both DOB (from demographics) and admission date
        self._calculate_age_from_dob(data)
        self._extract_allergies(data, text_sources, evidence_by_ref, warnings)
        self._extract_diagnoses(data, diagnosis_sources, evidence_by_ref, warnings)
        self._extract_history(data, text_sources, evidence_by_ref, warnings)
        self._extract_symptoms(data, text_sources, evidence_by_ref, warnings)
        self._extract_examination(data, text_sources, evidence_by_ref, warnings)
        self._extract_investigations(
            data, investigation_sources, evidence_by_ref, warnings
        )
        self._extract_procedures(data, text_sources, evidence_by_ref, warnings)
        self._extract_medications(data, medication_sources, evidence_by_ref, warnings)
        self._extract_follow_up(data, follow_up_sources, evidence_by_ref, warnings)
        self._extract_negation_indicated_conditions(data, diagnosis_sources, evidence_by_ref, warnings)
        self._extract_temporal_indicated_conditions(data, diagnosis_sources, evidence_by_ref, warnings)
        source_refs.update(
            self._extract_mapped_document_fields(
                data,
                context.mapped_document_extractions,
                warnings,
            )
        )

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

    @staticmethod
    def _clinical_text(text: str) -> str:
        """Exclude clearly labeled non-clinical appendix text from extraction."""
        marker = re.search(
            r"(?im)^[ \t]*(?:\d{1,2}[.)]\s*)?"
            r"(?:test\s+objectives?|disclaimer|medical\s+disclaimer|"
            r"not\s+medical\s+advice|educational\s+use\s+only)\b.*$",
            text,
        )
        return text[:marker.start()].rstrip() if marker else text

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
            if evidence_ref not in target.evidence_references:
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

    def _normalized_value_from_mapped_field(
        self,
        field: ExtractedField,
        upload_id: UUID,
        warnings: list[str],
        *,
        allow_uncertain: bool = False,
    ) -> NormalizedValue | None:
        if not field.value or field.status != "confirmed" and not (
            allow_uncertain and field.status == "uncertain"
        ):
            if field.status in ("uncertain", "conflicting"):
                warnings.append(
                    f"Structured extraction field was {field.status} and was not promoted: "
                    f"{field.value or 'value unavailable'}."
                )
            return None

        source_references: list[SourceReference] = []
        evidence_references: list[EvidenceReference] = []
        for item in field.evidence:
            if not item.source_text.strip():
                continue
            source_ref = f"upload:{upload_id}#page:{item.source_page}"
            method = item.extraction_method.lower()
            if "ocr" in method or "tesseract" in method:
                evidence_source = "ocr"
            elif method in ("anthropic", "provider"):
                evidence_source = "provider"
            elif method in ("native", "pypdf", "pymupdf"):
                evidence_source = "native"
            else:
                evidence_source = "unknown"
            source_references.append(
                SourceReference(
                    source_reference=source_ref,
                    raw_text=item.source_text,
                )
            )
            evidence_references.append(
                EvidenceReference(
                    evidence_source=evidence_source,
                    upload_id=upload_id,
                    page_number=item.source_page,
                    source_reference=source_ref,
                    supporting_text=item.source_text,
                    extraction_method=item.extraction_method,
                    confidence_metadata={"confidence": item.confidence},
                )
            )

        if not evidence_references:
            warnings.append(
                f"Structured extraction value '{field.value}' has no supporting evidence and was omitted."
            )
            return None

        return NormalizedValue(
            status="present",
            values=[field.value],
            selected_value=field.value,
            source_references=source_references,
            evidence_references=evidence_references,
            confidence=min(item.confidence for item in field.evidence),
            negation="uncertain" if field.status == "uncertain" else "affirmed",
        )

    @staticmethod
    def _merge_mapped_value(target: NormalizedValue, mapped: NormalizedValue) -> None:
        if target.status == "unknown":
            target.status = mapped.status
            target.values = list(mapped.values)
            target.selected_value = mapped.selected_value
            target.source_references = list(mapped.source_references)
            target.evidence_references = list(mapped.evidence_references)
            target.confidence = mapped.confidence
            target.negation = mapped.negation
            target.temporality = mapped.temporality
            return

        target.source_references.extend(
            reference for reference in mapped.source_references
            if reference not in target.source_references
        )
        target.evidence_references.extend(
            reference for reference in mapped.evidence_references
            if reference not in target.evidence_references
        )
        values = list(dict.fromkeys([*target.values, *mapped.values]))
        if len(values) > 1:
            target.status = "conflicting"
            target.values = values
            target.selected_value = None
            target.confidence = None
            target.negation = "unknown"
        elif target.negation == "unknown":
            target.negation = mapped.negation

    def _extract_mapped_document_fields(
        self,
        data: NormalizedClinicalData,
        extractions: dict[UUID, DischargeSummaryExtraction],
        warnings: list[str],
    ) -> set[str]:
        source_refs: set[str] = set()

        def merge(target: NormalizedValue, field: ExtractedField, upload_id: UUID) -> None:
            mapped = self._normalized_value_from_mapped_field(
                field, upload_id, warnings
            )
            if mapped is None:
                return
            self._merge_mapped_value(target, mapped)
            source_refs.update(
                reference.source_reference
                for reference in mapped.source_references
            )

        for upload_id, extraction in extractions.items():
            patient = extraction.page1.patient_details
            merge(data.patient_demographics.name, patient.patient_name, upload_id)
            merge(data.patient_demographics.medical_record_number, patient.uhid, upload_id)
            gender_field = patient.gender
            if gender_field.value:
                gender_field = gender_field.model_copy(
                    update={"value": gender_field.value.casefold()}
                )
            merge(data.patient_demographics.gender, gender_field, upload_id)
            merge(data.encounter_dates.admission_date, patient.admission_date, upload_id)
            merge(data.encounter_dates.discharge_date, patient.discharge_date, upload_id)

            diagnosis_field = extraction.page1.clinical_summary.diagnosis
            diagnosis_name = self._normalized_value_from_mapped_field(
                diagnosis_field,
                upload_id,
                warnings,
                allow_uncertain=True,
            )
            if diagnosis_name is not None:
                data.diagnoses.append(
                    Diagnosis(name=diagnosis_name, status="present")
                )
                source_refs.update(
                    reference.source_reference
                    for reference in diagnosis_name.source_references
                )

            investigation_field = extraction.page1.clinical_summary.investigation
            investigation_name = self._normalized_value_from_mapped_field(
                investigation_field, upload_id, warnings
            )
            if investigation_name is not None:
                data.investigations.append(
                    Investigation(name=investigation_name, status="present")
                )
                source_refs.update(
                    reference.source_reference
                    for reference in investigation_name.source_references
                )

            follow_up_field = extraction.page2.advice_on_follow_up
            follow_up_text = self._normalized_value_from_mapped_field(
                follow_up_field, upload_id, warnings
            )
            follow_up_date = self._normalized_value_from_mapped_field(
                extraction.page2.follow_up_date, upload_id, warnings
            )
            if follow_up_text is not None or follow_up_date is not None:
                instruction = FollowUpInstruction()
                if follow_up_text is not None:
                    instruction.text = follow_up_text
                    source_refs.update(
                        reference.source_reference
                        for reference in follow_up_text.source_references
                    )
                if follow_up_date is not None:
                    instruction.due_date = follow_up_date
                    source_refs.update(
                        reference.source_reference
                        for reference in follow_up_date.source_references
                    )
                data.follow_up.append(instruction)

            for row in extraction.page2.treatment_advised:
                medication = self._medication_from_mapped_row(row, upload_id, warnings)
                if medication is None:
                    continue
                data.medications.append(medication)
                for normalized_field in (
                    medication.name,
                    medication.dosage,
                    medication.route,
                    medication.frequency,
                ):
                    source_refs.update(
                        reference.source_reference
                        for reference in normalized_field.source_references
                    )

        return source_refs

    def _medication_from_mapped_row(
        self,
        row: MedicationRow,
        upload_id: UUID,
        warnings: list[str],
    ) -> Medication | None:
        name = self._normalized_value_from_mapped_field(
            row.medicine, upload_id, warnings
        )
        if name is None:
            return None

        medication = Medication(name=name, status="present")

        # Separate strength (per-unit concentration) from administered dose.
        # The medicine field may contain e.g. "Paracetamol 500mg" where 500mg
        # is the strength, not the administered dose.
        details = self._parse_medication_details(row.medicine.value or "")
        if details["strength"] is not None:
            strength_field = row.medicine.model_copy(
                update={"value": details["strength"]}
            )
            medication.strength = self._normalized_value_from_mapped_field(
                strength_field, upload_id, warnings
            ) or NormalizedValue(status="unknown")
        if details["dose"] is not None:
            dose_field = row.medicine.model_copy(
                update={"value": details["dose"]}
            )
            medication.dosage = self._normalized_value_from_mapped_field(
                dose_field, upload_id, warnings
            ) or NormalizedValue(status="unknown")

        medication.route = self._normalized_value_from_mapped_field(
            row.route, upload_id, warnings
        ) or NormalizedValue(status="unknown")

        instructions = row.instructions
        if instructions.value and re.search(
            r"\b(?:once|twice|thrice|daily|every\s+\d+\s*(?:hours?|days?)|"
            r"q\d+h|as needed|prn)\b",
            instructions.value,
            re.IGNORECASE,
        ):
            medication.frequency = self._normalized_value_from_mapped_field(
                instructions, upload_id, warnings
            ) or NormalizedValue(status="unknown")

        return medication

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
                self._add_value(
                    demo.date_of_birth, m.group(1), source_ref, m.group(0), evidence_by_ref
                )

            # MRN
            m = self._PATTERNS["mrn"].search(text)
            if m:
                self._add_value(
                    demo.medical_record_number, m.group(1), source_ref, m.group(0), evidence_by_ref
                )

            # IPD number (separate from MRN/UHID)
            m = self._PATTERNS["ipd_number"].search(text)
            if m:
                self._add_value(
                    demo.ipd_number, m.group(1), source_ref, m.group(0), evidence_by_ref
                )

            # Explicitly documented age
            m = self._PATTERNS["age_years"].search(text)
            if m:
                self._add_value(
                    demo.age, f"{m.group(1)} years", source_ref, m.group(0), evidence_by_ref
                )
                continue
            m = self._PATTERNS["age_months"].search(text)
            if m:
                self._add_value(
                    demo.age, f"{m.group(1)} months", source_ref, m.group(0), evidence_by_ref
                )
                continue
            m = self._PATTERNS["age_days"].search(text)
            if m:
                self._add_value(
                    demo.age, f"{m.group(1)} days", source_ref, m.group(0), evidence_by_ref
                )
                continue
            m = self._PATTERNS["age_hyphenated"].search(text)
            if m:
                self._add_value(
                    demo.age, f"{m.group(1)} years", source_ref, m.group(0), evidence_by_ref
                )
                continue

            # Gender
            m = self._PATTERNS["gender_male"].search(text)
            if m:
                self._add_value(demo.gender, "male", source_ref, m.group(0), evidence_by_ref)
            else:
                m = self._PATTERNS["gender_female"].search(text)
                if m:
                    self._add_value(
                        demo.gender, "female", source_ref, m.group(0), evidence_by_ref
                    )

    def _calculate_age_from_dob(self, data: NormalizedClinicalData) -> None:
        """Calculate patient age from date of birth and admission date.

        Uses the admission date as the reference date (never the current date),
        since historical encounters must not use today's date. Only calculates
        when both DOB and a valid admission date are available and parseable.

        If no explicit age is documented, records the calculated age.
        If an explicit age is documented, compares with the calculated age and
        preserves any conflict (does not overwrite the explicit value).
        """
        from datetime import date, datetime

        demo = data.patient_demographics
        dates = data.encounter_dates

        dob_str = demo.date_of_birth.selected_value
        adm_str = dates.admission_date.selected_value
        if not dob_str or not adm_str:
            return

        dob = self._parse_date(dob_str)
        adm = self._parse_date(adm_str)
        if dob is None or adm is None:
            return

        # Calculate age at admission date
        age_years = adm.year - dob.year
        if (adm.month, adm.day) < (dob.month, dob.day):
            age_years -= 1

        if age_years < 0 or age_years > 150:
            # Implausible age - do not record
            return

        calculated_value = f"{age_years} years"

        if demo.age.status == "unknown":
            # No explicit age - record calculated age with both source
            # evidence references preserved. The calculation is a
            # deterministic derivation, not an OCR-extracted value, so it
            # is never claimed to have appeared in the source document.
            source_refs = []
            for sr in demo.date_of_birth.source_references:
                source_refs.append(sr.source_reference)
            for sr in dates.admission_date.source_references:
                source_refs.append(sr.source_reference)

            raw_text = f"Calculated from DOB ({demo.date_of_birth.selected_value}) and admission date ({dates.admission_date.selected_value})"

            self._add_value(
                demo.age, calculated_value,
                source_refs[0] if source_refs else "calculated",
                raw_text,
                None,
                status_override="present",
            )

            # Add the second source reference (the one not used as primary
            # in _add_value) so both DOB and admission date provenance are
            # retained for the calculated age.
            if len(source_refs) > 1:
                primary_source = source_refs[0]
                secondary_source = source_refs[1]
                secondary_raw_text = raw_text
                demo.age.source_references.append(
                    SourceReference(
                        source_reference=secondary_source,
                        raw_text=secondary_raw_text[:200],
                    )
                )
                secondary_evidence_ref = self._make_evidence_reference(
                    secondary_source, secondary_raw_text, None
                )
                if secondary_evidence_ref not in demo.age.evidence_references:
                    demo.age.evidence_references.append(secondary_evidence_ref)
        else:
            # Explicit age exists - compare for conflict
            try:
                explicit_years = int(str(demo.age.selected_value).split()[0])
                if abs(explicit_years - age_years) > 1:
                    # Conflict: mark age as conflicting and add the calculated
                    # value as an alternative
                    demo.age.status = "conflicting"
                    demo.age.selected_value = None
                    if calculated_value not in demo.age.values:
                        demo.age.values.append(calculated_value)
            except (ValueError, AttributeError, TypeError):
                pass

    @staticmethod
    def _parse_date(date_str: str) -> date | None:
        """Parse a date string in common formats.

        India-first convention: DD/MM/YYYY is tried before MM/DD/YYYY so
        that ambiguous numeric dates (e.g. 01/02/1980) default to
        day-first interpretation. Unambiguous dates where the day exceeds
        12 (e.g. 02/13/1980) fall through to month-first parsing.
        ISO 8601 dates (YYYY-MM-DD) are preserved.
        """
        formats = [
            "%d/%m/%Y", "%d-%m-%Y", "%d.%m.%Y",
            "%m/%d/%Y", "%m-%d-%Y",
            "%Y-%m-%d",
            "%d %B %Y", "%d %b %Y",
            "%B %d, %Y", "%b %d, %Y",
        ]
        for fmt in formats:
            try:
                return datetime.strptime(date_str.strip(), fmt).date()
            except ValueError:
                continue
        return None

    def _extract_encounter_dates(
        self, data: NormalizedClinicalData, sources: list[tuple[str, str]],
        evidence_by_ref: dict[str, EvidenceSourceInfo] | None, warnings: list[str]
    ) -> None:
        dates = data.encounter_dates

        for source_ref, text in sources:
            m = self._PATTERNS["admission_date"].search(text)
            if m:
                self._add_value(
                    dates.admission_date, m.group(1), source_ref, m.group(0), evidence_by_ref
                )

            m = self._PATTERNS["discharge_date"].search(text)
            if m:
                self._add_value(
                    dates.discharge_date, m.group(1), source_ref, m.group(0), evidence_by_ref
                )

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
                if re.search(
                    r"\bprovisional\s+diagnosis\b",
                    text[max(0, m.start() - 32):m.end()],
                    re.IGNORECASE,
                ):
                    negation = "uncertain"
                supporting_text = m.group(0)
                ev_ref = self._make_evidence_reference(
                    source_ref, supporting_text, evidence_by_ref
                )
                captured = re.sub(
                    r"^(?:of|is|was)\s+",
                    "",
                    m.group(1).strip(),
                    flags=re.IGNORECASE,
                )
                for condition in self._split_conditions(captured):
                    dx = Diagnosis(
                        name=NormalizedValue(
                            status="present",
                            values=[condition],
                            selected_value=condition,
                            source_references=[
                                SourceReference(
                                    source_reference=source_ref,
                                    raw_text=supporting_text,
                                )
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
        relevant_history_pattern = re.compile(
            r"^\s*(?:\d{1,2}[.)]\s*)?relevant\s+history\s*:?\s*$"
            r"\n(?P<body>.*?)(?=^\s*\d{1,2}[.)]\s+|\Z)",
            re.IGNORECASE | re.MULTILINE | re.DOTALL,
        )
        history_patterns = (
            (r"\b(past\s+medical\s+history)\s*:?\s*([^.;\n]+)", "past medical history"),
            (r"\b(family\s+history)\s*:?\s*([^.;\n]+)", "family history"),
            (r"\b(social\s+history)\s*:?\s*([^.;\n]+)", "social history"),
            (r"\b(pmh)\s*:?\s*([^.;\n]+)", "pmh"),
            (r"\bhistory\s+of\s+([^.;\n]+)", "history"),
        )
        for source_ref, text in sources:
            section = relevant_history_pattern.search(text)
            if section:
                history_count_before = len(data.history)
                sentences = re.split(
                    r"(?<=[.!?])\s+",
                    section.group("body").strip(),
                )
                for sentence in sentences:
                    sentence = sentence.strip(" \t\r\n.;")
                    if not sentence or re.search(
                        r"\ballerg(?:y|ies)\b|"
                        r"\b(?:this|these)\s+(?:is|are)\s+"
                        r"(?:an?\s+)?(?:invented|fictional)\b|"
                        r"\bnot\s+a\s+statement\s+about\s+any\s+real\s+person\b",
                        sentence,
                        re.IGNORECASE,
                    ):
                        continue
                    supporting_text = sentence
                    ev_ref = self._make_evidence_reference(
                        source_ref, supporting_text, evidence_by_ref
                    )
                    negation = (
                        "negated"
                        if re.match(
                            r"\s*(?:no|denies?|without)\b",
                            sentence,
                            re.IGNORECASE,
                        )
                        else "affirmed"
                    )
                    value_status = "absent" if negation == "negated" else "present"
                    data.history.append(
                        HistoryEntry(
                            category="relevant history",
                            text=NormalizedValue(
                                status=value_status,
                                values=[sentence],
                                selected_value=sentence,
                                source_references=[
                                    SourceReference(
                                        source_reference=source_ref,
                                        raw_text=supporting_text,
                                    )
                                ],
                                evidence_references=[ev_ref],
                                negation=negation,
                                temporality="historical",
                            ),
                        )
                    )
                if len(data.history) > history_count_before:
                    continue

            for pattern, category in history_patterns:
                match = re.search(pattern, text, re.IGNORECASE)
                if match is None:
                    continue
                history_text = match.group(match.lastindex or 0).strip()
                history_text = re.split(
                    r",\s*(?:but|however|currently|now)\b",
                    history_text,
                    maxsplit=1,
                    flags=re.IGNORECASE,
                )[0].strip()
                if not history_text:
                    continue
                supporting_text = match.group(0)
                ev_ref = self._make_evidence_reference(
                    source_ref, supporting_text, evidence_by_ref
                )
                negation = self._detect_negation(text, match)
                data.history.append(
                    HistoryEntry(
                        category=category,
                        text=NormalizedValue(
                            status="present",
                            values=[history_text],
                            selected_value=history_text,
                            source_references=[
                                SourceReference(
                                    source_reference=source_ref,
                                    raw_text=supporting_text,
                                )
                            ],
                            evidence_references=[ev_ref],
                            negation=negation,
                            temporality="historical",
                        ),
                    )
                )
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
                supporting_text = m.group(0)
                ev_ref = self._make_evidence_reference(
                    source_ref, supporting_text, evidence_by_ref
                )
                sym = Symptom(
                    name=NormalizedValue(
                        status="present",
                        values=[m.group(1).strip()],
                        selected_value=m.group(1).strip(),
                        source_references=[
                            SourceReference(
                                source_reference=source_ref,
                                raw_text=supporting_text,
                            )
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
        systems = {
            "cardiovascular": ("cardiovascular",),
            "respiratory": ("respiratory", "chest"),
            "abdominal": ("abdominal",),
            "neurological": ("neurological",),
        }
        for source_ref, text in sources:
            for system, aliases in systems.items():
                supporting_text = ""
                match = None
                for candidate in re.finditer(
                    r"\b(?:" + "|".join(aliases) + r")\b",
                    text,
                    re.IGNORECASE,
                ):
                    sentence_start = max(
                        text.rfind(delimiter, 0, candidate.start()) + 1
                        for delimiter in ".!?;\n"
                    )
                    sentence_ends = [
                        index for delimiter in ".!?;\n"
                        if (index := text.find(delimiter, candidate.end())) >= 0
                    ]
                    sentence_end = min(sentence_ends) if sentence_ends else len(text)
                    candidate_text = text[sentence_start:sentence_end].strip()
                    if re.search(
                        r"\b(?:exam(?:ination)?|shows?|reveals?|normal|abnormal|"
                        r"clear|tender|wheeze|rales|murmur|soft|distended)\b",
                        candidate_text,
                        re.IGNORECASE,
                    ):
                        match = candidate
                        supporting_text = candidate_text
                        break
                if match is None:
                    continue
                negation = self._detect_negation(text, match)
                temporality = self._detect_temporality(text, match)
                ev_ref = self._make_evidence_reference(
                    source_ref, supporting_text, evidence_by_ref
                )
                finding = ExaminationFinding(
                    system=system,
                    finding=NormalizedValue(
                        status="present",
                        values=[supporting_text],
                        selected_value=supporting_text,
                        source_references=[
                            SourceReference(
                                source_reference=source_ref,
                                raw_text=supporting_text,
                            )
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
        section_pattern = re.compile(
            r"^\s*(?:\d{1,2}[.)]\s*)?investigations?\s*:?\s*$"
            r"\n(?P<body>.*?)(?=^\s*\d{1,2}[.)]\s+|\Z)",
            re.IGNORECASE | re.MULTILINE | re.DOTALL,
        )
        lab_result_pattern = re.compile(
            r"(?P<name>[A-Za-z][A-Za-z /-]*?)\s+"
            r"(?P<result>\d[\d,]*(?:\.\d+)?)\s*"
            r"(?P<unit>[A-Za-zµ°]+(?:/[A-Za-zµ]+)?|/[A-Za-zµ]+|%)\s*$"
        )
        imaging_result_pattern = re.compile(
            r"(?P<name>(?:chest\s+)?(?:x-ray|ct\s+scan|mri|ultrasound))"
            r"\s+(?:report\s*)?:\s*(?P<result>.+)",
            re.IGNORECASE | re.DOTALL,
        )

        def normalized_value(
            value: str, source_ref: str, supporting_text: str
        ) -> NormalizedValue:
            return NormalizedValue(
                status="present",
                values=[value],
                selected_value=value,
                source_references=[
                    SourceReference(
                        source_reference=source_ref,
                        raw_text=supporting_text,
                    )
                ],
                evidence_references=[
                    self._make_evidence_reference(
                        source_ref, supporting_text, evidence_by_ref
                    )
                ],
            )

        for source_ref, text in sources:
            section = section_pattern.search(text)
            if section:
                body = section.group("body")
                segments = re.split(r";|\.\s+(?=[A-Za-z])", body)
                for raw_segment in segments:
                    segment = raw_segment.strip(" \t\r\n.;")
                    if not segment:
                        continue
                    imaging_match = imaging_result_pattern.fullmatch(segment)
                    lab_match = lab_result_pattern.fullmatch(segment)
                    if imaging_match:
                        name = re.sub(
                            r"\s+", " ", imaging_match.group("name").strip()
                        )
                        result = re.sub(
                            r"\s+", " ", imaging_match.group("result")
                        ).strip()
                        data.investigations.append(
                            Investigation(
                                name=normalized_value(name, source_ref, segment),
                                result=normalized_value(result, source_ref, segment),
                                status="present",
                            )
                        )
                    elif lab_match:
                        data.investigations.append(
                            Investigation(
                                name=normalized_value(
                                    lab_match.group("name").strip(),
                                    source_ref,
                                    segment,
                                ),
                                result=normalized_value(
                                    lab_match.group("result"),
                                    source_ref,
                                    segment,
                                ),
                                unit=normalized_value(
                                    lab_match.group("unit"),
                                    source_ref,
                                    segment,
                                ),
                                status="present",
                            )
                        )
                continue

            for name, pattern in (
                ("blood test", r"\bblood\s+tests?\b"),
                ("lab test", r"\blaboratory\s+tests?\b|\blab\s+tests?\b"),
                ("x-ray", r"\bx-ray\b"),
                ("ct scan", r"\bct\s+scan\b"),
                ("mri", r"\bmri\b"),
                ("ultrasound", r"\bultrasound\b"),
            ):
                match = re.search(pattern, text, re.IGNORECASE)
                if match:
                    supporting_text = match.group(0)
                    data.investigations.append(
                        Investigation(
                            name=normalized_value(
                                name, source_ref, supporting_text
                            ),
                            status="present",
                        )
                    )

    def _extract_procedures(
        self, data: NormalizedClinicalData, sources: list[tuple[str, str]],
        evidence_by_ref: dict[str, EvidenceSourceInfo] | None, warnings: list[str]
    ) -> None:
        procedure_patterns = (
            r"\b(?:underwent|received|performed|had|scheduled\s+for|planned\s+for)"
            r"\s+(?:a\s+)?(?P<name>surgery|procedure|operation|biopsy)\b"
            r"[^.!?;\n]*",
            r"\b(?P<name>surgery|procedure|operation|biopsy)\s*:\s*[^.!?;\n]+",
        )
        for source_ref, text in sources:
            m = next(
                (
                    match
                    for pattern in procedure_patterns
                    if (match := re.search(pattern, text, re.IGNORECASE))
                ),
                None,
            )
            if m:
                supporting_text = m.group(0).strip()
                ev_ref = self._make_evidence_reference(
                    source_ref, supporting_text, evidence_by_ref
                )
                name = m.group("name").lower()
                negation = self._detect_negation(text, m)
                temporality = self._detect_temporality(text, m)
                data.procedures.append(
                    Procedure(
                        name=NormalizedValue(
                            status="present",
                            values=[name],
                            selected_value=name,
                            source_references=[
                                SourceReference(
                                    source_reference=source_ref,
                                    raw_text=supporting_text,
                                )
                            ],
                            evidence_references=[ev_ref],
                            negation=negation,
                            temporality=temporality,
                        ),
                        status="present",
                    )
                )

    def _extract_follow_up(
        self, data: NormalizedClinicalData, sources: list[tuple[str, str]],
        evidence_by_ref: dict[str, EvidenceSourceInfo] | None, warnings: list[str]
    ) -> None:
        for source_ref, text in sources:
            m = self._PATTERNS["follow_up"].search(text)
            instruction: str | None = m.group(1).strip() if m else None
            if m is None:
                m = re.search(
                    r"(?im)^\s*(?:\d{1,2}[.)]\s*)?follow[\s-]?up"
                    r"(?:\s+plan)?\s*$\n\s*"
                    r"(?P<instruction>(?:review|return|contact|attend)\b[^\n]+)",
                    text,
                )
                if m is not None:
                    instruction = re.split(
                        r"\breturn precautions\b",
                        m.group("instruction"),
                        maxsplit=1,
                        flags=re.IGNORECASE,
                    )[0].strip()
            if m:
                supporting_text = m.group(0)
                ev_ref = self._make_evidence_reference(
                    source_ref, supporting_text, evidence_by_ref
                )
                negation = self._detect_negation(text, m)
                temporality = self._detect_temporality(text, m)
                fu = FollowUpInstruction(
                    text=NormalizedValue(
                        status="present",
                        values=[instruction] if instruction else [],
                        selected_value=instruction,
                        source_references=[
                            SourceReference(
                                source_reference=source_ref,
                                raw_text=supporting_text,
                            )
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
                    if re.search(
                        r"\bno\s+known\b|\b(?:none|nil)\b",
                        m.group(0),
                        re.IGNORECASE,
                    ):
                        continue
                    supporting_text = m.group(0)
                    ev_ref = self._make_evidence_reference(
                        source_ref, supporting_text, evidence_by_ref
                    )
                    negation = self._detect_negation(text, m)
                    temporality = self._detect_temporality(text, m)
                    allergy = Allergy(
                        allergen=NormalizedValue(
                            status="present",
                            values=[allergy_name.strip()],
                            selected_value=allergy_name.strip(),
                            source_references=[
                                SourceReference(
                                    source_reference=source_ref,
                                    raw_text=supporting_text,
                                )
                            ],
                            evidence_references=[ev_ref],
                            negation=negation,
                            temporality=temporality,
                        ),
                        status="present",
                    )
                    data.allergies.append(allergy)

    _MEDICATION_NON_DRUG_PHRASES = (
        "not a real",
        "fictional",
        "simulated",
        "test entries",
        "must not be used",
        "for testing",
        "administration record",
        "medication list",
        "medication chart",
        "ward / bed",
        "ward/bed",
        "outpatient clinic",
        "room air",
        "exertion",
        "not documented",
    )
    _MEDICATION_CUE_RE = re.compile(
        r"\b(?:\d+(?:\.\d+)?\s*(?:mg|mcg|g|ml|l|iu|units?|%)|"
        r"tablet|tablets|capsule|capsules|syrup|injection|infusion|drops|inhaler|cream|ointment|patch|"
        r"oral|orally|iv|im|sc|bd|od|tds|qid|daily|twice|once|hourly)\b",
        re.IGNORECASE,
    )
    _MEDICATION_PROSE_RE = re.compile(
        r"\b(?:are|is|were|was|must|should|recorded|described|listed|assigned|coordinated|entries|entry)\b",
        re.IGNORECASE,
    )

    @classmethod
    def _is_valid_medication_candidate(
        cls, trigger: str, has_colon: bool, value: str
    ) -> bool:
        """Filter out non-medication prose, headers, and disclaimers."""
        cleaned = value.strip()
        if len(cleaned) < 2 or len(cleaned) > 160:
            return False
        lowered = cleaned.lower()
        if any(phrase in lowered for phrase in cls._MEDICATION_NON_DRUG_PHRASES):
            return False
        if not has_colon and trigger.lower() in {"medication", "medicine"}:
            # Unlabeled "medication ..." / "medicine ..." in running text is usually
            # a heading, department name, or prose unless it carries a dosing cue
            # and does not read like a descriptive sentence.
            if cls._MEDICATION_PROSE_RE.search(cleaned):
                return False
            if not cls._MEDICATION_CUE_RE.search(cleaned):
                return False
        return True

    # ------------------------------------------------------------------
    # Medication strength vs administered dose parsing
    # ------------------------------------------------------------------

    _STRENGTH_RE = re.compile(
        r"\b(U-\d+|\d[\d,]*(?:\.\d+)?\s*units/ml|\d[\d,]*(?:\.\d+)?\s*(mg|mcg|g|ml|iu|%))\b",
        re.IGNORECASE,
    )
    _DOSE_RE = re.compile(
        r"\b(one|two|three|four|five|six|seven|eight|nine|ten|\d[\d,]*(?:\.\d+)?)\s*"
        r"(units?|tablet|capsule|pill)s?\b",
        re.IGNORECASE,
    )
    _ROUTE_RE = re.compile(
        r"\b(oral|orally|iv|im|sc|subcutaneously|topically|inhaled|nebulized|pr|per rectum)\b",
        re.IGNORECASE,
    )
    _FREQUENCY_RE = re.compile(
        r"\b(once\s+weekly|twice\s+weekly|three\s+times\s+daily|twice\s+daily|"
        r"once\s+daily|thrice\s+daily|once|twice|thrice|daily|"
        r"every\s+\d+\s*(?:hours?|days?)|q\d+h|as\s*needed|prn|"
        r"at\s*night|after\s*meals|before\s*meals|with\s*food|without\s*food)\b",
        re.IGNORECASE,
    )

    def _parse_medication_details(
        self, candidate: str
    ) -> dict[str, str | None]:
        """Parse a medication candidate string into name, strength, dose, route, frequency.

        Strength (per-unit concentration) is deliberately kept separate from
        administered dose (quantity taken at once).  Strength is never used
        to infer a dose, and no dose is assumed when none is documented.

        Returns a dict with keys: name, strength, dose, route, frequency.
        All values are None when not found.
        """
        text = candidate.strip()
        result: dict[str, str | None] = {
            "name": text,
            "strength": None,
            "dose": None,
            "route": None,
            "frequency": None,
        }

        strength_match = self._STRENGTH_RE.search(text)
        # Use finditer for doses so we can skip sub-matches that overlap
        # with the strength match (e.g. "100 units" within "100 units/mL").
        dose_matches = [
            m for m in self._DOSE_RE.finditer(text)
            if not (strength_match and m.start() == strength_match.start())
        ]
        dose_match = dose_matches[0] if dose_matches else None

        # Determine the name: text before the first strength/dose match.
        first_match = None
        if strength_match and dose_match:
            first_match = (
                strength_match
                if strength_match.start() < dose_match.start()
                else dose_match
            )
        elif strength_match:
            first_match = strength_match
        elif dose_match:
            first_match = dose_match

        if first_match is not None:
            result["name"] = text[: first_match.start()].strip(" ,;:.-") or text

        if strength_match is not None:
            result["strength"] = strength_match.group(0).strip()

        if dose_match is not None:
            result["dose"] = dose_match.group(0).strip()

        # Route and frequency are searched in the full candidate text so
        # they are found regardless of position relative to strength/dose.
        route_match = self._ROUTE_RE.search(text)
        if route_match is not None:
            result["route"] = route_match.group(0).strip()

        freq_match = self._FREQUENCY_RE.search(text)
        if freq_match is not None:
            result["frequency"] = freq_match.group(0).strip()

        return result

    def _extract_medications(
        self, data: NormalizedClinicalData, sources: list[tuple[str, str]],
        evidence_by_ref: dict[str, EvidenceSourceInfo] | None, warnings: list[str]
    ) -> None:
        for source_ref, text in sources:
            for m in self._PATTERNS["medication"].finditer(text):
                trigger = m.group("trigger")
                has_colon = ":" in m.group("sep")
                candidate = m.group("value").strip()
                if not self._is_valid_medication_candidate(trigger, has_colon, candidate):
                    continue
                supporting_text = m.group(0)
                ev_ref = self._make_evidence_reference(
                    source_ref, supporting_text, evidence_by_ref
                )
                negation = self._detect_negation(text, m)
                temporality = self._detect_temporality(text, m)
                med = Medication(
                    name=NormalizedValue(
                        status="present",
                        values=[candidate],
                        selected_value=candidate,
                        source_references=[
                            SourceReference(
                                source_reference=source_ref,
                                raw_text=supporting_text,
                            )
                        ],
                        evidence_references=[ev_ref],
                        negation=negation,
                        temporality=temporality,
                    ),
                    status="present",
                )
                # Parse strength vs administered dose separately; never
                # infer dose from strength.
                details = self._parse_medication_details(candidate)
                if details["strength"] is not None:
                    med.strength = NormalizedValue(
                        status="present",
                        values=[details["strength"]],
                        selected_value=details["strength"],
                        source_references=[
                            SourceReference(
                                source_reference=source_ref,
                                raw_text=supporting_text,
                            )
                        ],
                        evidence_references=[ev_ref],
                        negation=negation,
                        temporality=temporality,
                    )
                if details["dose"] is not None:
                    med.dosage = NormalizedValue(
                        status="present",
                        values=[details["dose"]],
                        selected_value=details["dose"],
                        source_references=[
                            SourceReference(
                                source_reference=source_ref,
                                raw_text=supporting_text,
                            )
                        ],
                        evidence_references=[ev_ref],
                        negation=negation,
                        temporality=temporality,
                    )
                if details["route"] is not None:
                    med.route = NormalizedValue(
                        status="present",
                        values=[details["route"]],
                        selected_value=details["route"],
                        source_references=[
                            SourceReference(
                                source_reference=source_ref,
                                raw_text=supporting_text,
                            )
                        ],
                        evidence_references=[ev_ref],
                        negation=negation,
                        temporality=temporality,
                    )
                if details["frequency"] is not None:
                    med.frequency = NormalizedValue(
                        status="present",
                        values=[details["frequency"]],
                        selected_value=details["frequency"],
                        source_references=[
                            SourceReference(
                                source_reference=source_ref,
                                raw_text=supporting_text,
                            )
                        ],
                        evidence_references=[ev_ref],
                        negation=negation,
                        temporality=temporality,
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
                ev_ref = self._make_evidence_reference(
                    source_ref, match_text, evidence_by_ref
                )
                dx = Diagnosis(
                    name=NormalizedValue(
                        status="present",
                        values=[condition],
                        selected_value=condition,
                        source_references=[
                            SourceReference(
                                source_reference=source_ref,
                                raw_text=match_text,
                            )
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
                supporting_text = text[full_start:full_end]
                ev_ref = self._make_evidence_reference(
                    source_ref, supporting_text, evidence_by_ref
                )
                dx = Diagnosis(
                    name=NormalizedValue(
                        status="present",
                        values=[condition],
                        selected_value=condition,
                        source_references=[
                            SourceReference(
                                source_reference=source_ref,
                                raw_text=supporting_text,
                            )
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
        if data.patient_demographics.age.status == "unknown":
            data.missing_fields.append("patient_demographics.age")
        if data.patient_demographics.gender.status == "unknown":
            data.missing_fields.append("patient_demographics.gender")
        if data.patient_demographics.medical_record_number.status == "unknown":
            data.missing_fields.append("patient_demographics.medical_record_number")
        if data.patient_demographics.ipd_number.status == "unknown":
            data.missing_fields.append("patient_demographics.ipd_number")

        # Check encounter dates
        if data.encounter_dates.admission_date.status == "unknown":
            data.missing_fields.append("encounter_dates.admission_date")
        if data.encounter_dates.discharge_date.status == "unknown":
            data.missing_fields.append("encounter_dates.discharge_date")

        # Check for conflicting fields
        for field_name, nv in [
            ("patient_demographics.name", data.patient_demographics.name),
            ("patient_demographics.date_of_birth", data.patient_demographics.date_of_birth),
            ("patient_demographics.age", data.patient_demographics.age),
            ("patient_demographics.gender", data.patient_demographics.gender),
            ("patient_demographics.medical_record_number", data.patient_demographics.medical_record_number),
            ("patient_demographics.ipd_number", data.patient_demographics.ipd_number),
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
