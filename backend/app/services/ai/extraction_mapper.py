"""Mapper that converts raw PDF extraction results to structured discharge summary extraction schema.

This service deterministically extracts clinical information from native PDF text
and/or OCR output, mapping it to the DischargeSummaryExtraction schema with evidence tracking.

Never invents values. If information is absent, keeps it missing and flags it for doctor review.
"""

from __future__ import annotations

from dataclasses import dataclass
import re
from datetime import datetime, timezone

from app.core.performance import measure_operation
from app.services.ai.extraction_contracts import (
    DocumentExtractionResult,
    NativeTextSpan,
    PageExtraction,
)
from app.services.ai.extraction_schema import (
    DischargeSummaryExtraction,
    Evidence,
    Page1Data,
    Page2Data,
    Page3Data,
    ExtractionStatus,
    ExtractedField,
    MedicationRow,
    PatientDetails,
    ClinicalSummary,
)


@dataclass(frozen=True)
class _SourceValue:
    value: str
    source_text: str
    page: PageExtraction


def _clean_text(value: str) -> str:
    return re.sub(r"\s+", " ", value).strip()


def _layout_lines(page: PageExtraction) -> list[list[NativeTextSpan]]:
    spans = sorted(page._native_text_spans, key=lambda span: (-span.y, span.x))
    lines: list[list[NativeTextSpan]] = []
    for span in spans:
        if lines and abs(lines[-1][0].y - span.y) <= 2.0:
            lines[-1].append(span)
        else:
            lines.append([span])
    return [sorted(line, key=lambda span: span.x) for line in lines]


_TEST_OBJECTIVES_HEADING = re.compile(
    r"^\s*(?:\d{1,2}[.)]\s*)?test\s+objectives?\b",
    re.IGNORECASE,
)


def _text_before_test_objectives(text: str) -> str:
    lines = text.splitlines(keepends=True)
    for index, line in enumerate(lines):
        if _TEST_OBJECTIVES_HEADING.match(line):
            return "".join(lines[:index])
    return text


def _clinical_layout_lines(page: PageExtraction) -> list[list[NativeTextSpan]]:
    lines = _layout_lines(page)
    for index, line in enumerate(lines):
        line_text = _clean_text(" ".join(span.text for span in line))
        if _TEST_OBJECTIVES_HEADING.match(line_text):
            return lines[:index]
    return lines


def _label_line_value(text: str, labels: str) -> tuple[bool, str | None]:
    cleaned = _clean_text(text)
    if re.fullmatch(labels, cleaned, re.IGNORECASE):
        return True, None
    match = re.match(
        rf"^(?:{labels})\s*(?::|：|[-–])\s*(?P<value>.+?)\s*$",
        cleaned,
        re.IGNORECASE,
    )
    if match:
        return True, match.group("value")
    match = re.match(
        rf"^(?:{labels})\s+(?P<value>.+?)\s*$",
        cleaned,
        re.IGNORECASE,
    )
    if match:
        return True, match.group("value")
    return False, None


_KNOWN_LABEL_LINE = re.compile(
    r"^(?:field|fictional record|patient name|patient number|patient id|"
    r"age(?:\s*/\s*sex)?|sex|gender|date of birth|admission date|discharge date|"
    r"hospital|department|ward(?:\s*/\s*bed)?|consultant|resident doctor|"
    r"treating consultant|referring doctor|tpa|insurance|uhid|ipd|page\s+\d+|"
    r"\d+[.)]\s+.+)$",
    re.IGNORECASE,
)
_PAGE_BREAK_LINE = re.compile(r"^(?:page\s+\d+|[-\s]*page\s+break[-\s]*)$", re.IGNORECASE)


def _find_text_label_value(text: str, labels: str) -> tuple[str, str] | None:
    lines = text.splitlines()
    for index, line in enumerate(lines):
        is_label, value = _label_line_value(line, labels)
        if value:
            return value, line.strip()
        if not is_label:
            continue
        following = ""
        for candidate in lines[index + 1 :]:
            candidate = candidate.strip()
            if not candidate:
                continue
            if _PAGE_BREAK_LINE.fullmatch(_clean_text(candidate)):
                continue
            if _KNOWN_LABEL_LINE.fullmatch(_clean_text(candidate)):
                break
            following = candidate
            break
        if following and not _KNOWN_LABEL_LINE.fullmatch(_clean_text(following)):
            return following, f"{line.strip()}\n{following}"
    return None


def _find_page_label_value(
    page: PageExtraction,
    labels: str,
) -> _SourceValue | None:
    for line in _clinical_layout_lines(page):
        for index, span in enumerate(line):
            is_label, value = _label_line_value(span.text, labels)
            if value:
                return _SourceValue(value, span.text.strip(), page)
            if not is_label:
                continue
            following = next(
                (
                    candidate
                    for candidate in line[index + 1 :]
                    if candidate.x > span.x and _clean_text(candidate.text)
                ),
                None,
            )
            if following:
                return _SourceValue(
                    _clean_text(following.text),
                    f"{span.text.strip()}\n{following.text.strip()}",
                    page,
                )

    text_match = _find_text_label_value(
        _text_before_test_objectives(page.text),
        labels,
    )
    if text_match:
        value, source_text = text_match
        return _SourceValue(value, source_text, page)
    return None


def _find_label_value(
    pages: list[PageExtraction],
    labels: str,
) -> _SourceValue | None:
    for page in pages:
        source = _find_page_label_value(page, labels)
        if source:
            return source
    return None


def _field_from_source(
    source: _SourceValue | None,
    value: str | None = None,
    *,
    status: ExtractionStatus = "confirmed",
    warning: str | None = None,
) -> ExtractedField:
    if source is None or value is None or not value.strip():
        return ExtractedField()
    field = ExtractedField(
        value=value.strip(),
        status=status,
        evidence=[
            Evidence(
                source_page=source.page.page_number,
                source_text=source.source_text,
                confidence=100,
                extraction_method="ocr" if source.page.ocr_applied else "native",
            )
        ],
    )
    if warning:
        field.warnings.append(warning)
    return field


def _field_from_text_value(value: str | None) -> ExtractedField:
    if not value:
        return ExtractedField()
    return ExtractedField(value=value, status="confirmed")


def _extract_age_and_sex(value: str) -> tuple[str | None, str | None]:
    age_match = re.match(
        r"\s*(?P<age>\d{1,3})\s*(?:years?|yrs?|y/o|yo)?\b",
        value,
        re.IGNORECASE,
    )
    age = age_match.group("age") if age_match else None
    if age and not 0 <= int(age) <= 120:
        age = None
    sex_match = re.search(r"\b(?P<sex>male|female|m|f)\b", value, re.IGNORECASE)
    sex = sex_match.group("sex") if sex_match else None
    if sex:
        sex = {"m": "Male", "f": "Female"}.get(sex.lower(), sex.capitalize())
    return age, sex


_DATE_PATTERN = re.compile(
    r"""
    (?P<date>
        \b\d{4}[-/]\d{1,2}[-/]\d{1,2}\b
        |
        \b\d{1,2}[-/]\d{1,2}[-/]\d{2,4}\b
        |
        \b\d{1,2}\s+(?:jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|jun(?:e)?|
            jul(?:y)?|aug(?:ust)?|sep(?:t(?:ember)?)?|oct(?:ober)?|nov(?:ember)?|
            dec(?:ember)?)\.?,?\s+\d{4}\b
        |
        \b(?:jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|jun(?:e)?|jul(?:y)?|
            aug(?:ust)?|sep(?:t(?:ember)?)?|oct(?:ober)?|nov(?:ember)?|dec(?:ember)?)\s+
            \d{1,2},?\s+\d{4}\b
    )
    (?:\s*(?:,|\bat\b)?\s*(?P<time>\d{1,2}:\d{2}(?::\d{2})?\s*(?:a\.?m\.?|p\.?m\.?)?))?
    """,
    re.IGNORECASE | re.VERBOSE,
)


def _parse_date_time(value: str) -> tuple[str | None, str | None]:
    match = _DATE_PATTERN.search(value)
    if not match:
        return None, None
    date_value = _clean_text(match.group("date")).rstrip(",")
    time_value = _clean_text(match.group("time") or "") or None
    return date_value, time_value


def extract_uhid(text: str) -> ExtractedField:
    """Extract the explicit UHID or patient identifier from text."""
    source = _find_text_label_value(
        text,
        r"(?:u\.?\s*h\.?\s*i\.?\s*d\.?|patient\s+(?:number|id|identifier))",
    )
    return _field_from_text_value(source[0] if source else None)


def extract_ipd_number(text: str) -> ExtractedField:
    """Extract IPD number from text."""
    field = ExtractedField()
    matches = re.findall(r"IPD[:\s]+(\S+)", text, re.IGNORECASE)
    if matches:
        value = matches[0]
        field.value = value
        field.status = "confirmed"
    return field


def extract_patient_name(text: str) -> ExtractedField:
    """Extract patient name from text."""
    match = _find_text_label_value(text, r"(?:patient\s+name|name\s+of\s+patient)")
    return _field_from_text_value(match[0] if match else None)


def extract_address(text: str) -> ExtractedField:
    """Extract patient address from text."""
    field = ExtractedField()
    # Look for address pattern - text after "Address:" until next section
    matches = re.findall(r"Address[:\s]+(.+?)(?=\n(?:Patient|Gender|Age|Phone|UHID|IPD)|$)", text, re.IGNORECASE)
    if matches:
        value = matches[0].strip()
        field.value = value
        field.status = "confirmed"
    return field


def extract_age(text: str) -> ExtractedField:
    """Extract patient age from text."""
    source = _find_text_label_value(text, r"(?:patient\s+age|age(?:\s*/\s*sex)?)")
    age, _ = _extract_age_and_sex(source[0]) if source else (None, None)
    return _field_from_text_value(age)


def extract_gender(text: str) -> ExtractedField:
    """Extract patient gender from text."""
    source = _find_text_label_value(
        text,
        r"(?:gender|sex|age\s*/\s*sex)",
    )
    _, sex = _extract_age_and_sex(source[0]) if source else (None, None)
    return _field_from_text_value(sex)


def extract_treating_consultant(text: str) -> ExtractedField:
    """Extract treating consultant from text."""
    field = ExtractedField()
    matches = re.findall(r"Treating Consultant[:\s]+(.+?)(?:\n|Referring|TPA|IPD|UHID)", text, re.IGNORECASE)
    if matches:
        value = matches[0].strip()
        field.value = value
        field.status = "confirmed"
    return field


def extract_referring_doctor(text: str) -> ExtractedField:
    """Extract referring doctor from text."""
    field = ExtractedField()
    matches = re.findall(r"Ref[.\s]?By[:\s]+(.+?)(?:\n|TPA|IPD|UHID|Admission)", text, re.IGNORECASE)
    if matches:
        value = matches[0].strip()
        field.value = value
        field.status = "confirmed"
    return field


def extract_tpa(text: str) -> ExtractedField:
    """Extract TPA information from text."""
    field = ExtractedField()
    matches = re.findall(r"TPA[:\s]+(.+?)(?:\n|Insurance|Patient|Admission)", text, re.IGNORECASE)
    if matches:
        value = matches[0].strip()
        field.value = value
        field.status = "confirmed"
    return field


def extract_insurance(text: str) -> ExtractedField:
    """Extract insurance information from text."""
    field = ExtractedField()
    matches = re.findall(r"Insurance[:\s]+(.+?)(?:\n|TPA|Discharge|Admission)", text, re.IGNORECASE)
    if matches:
        value = matches[0].strip()
        field.value = value
        field.status = "confirmed"
    return field


def extract_admission_date(text: str) -> ExtractedField:
    """Extract admission date from text."""
    match = _find_text_label_value(text, r"(?:admission\s+date|admitted\s+on)")
    date_value, _ = _parse_date_time(match[0]) if match else (None, None)
    return _field_from_text_value(date_value)


def extract_discharge_date(text: str) -> ExtractedField:
    """Extract discharge date from text."""
    match = _find_text_label_value(text, r"(?:discharge\s+date|discharged\s+on)")
    date_value, _ = _parse_date_time(match[0]) if match else (None, None)
    return _field_from_text_value(date_value)


def extract_chief_complaints(text: str) -> ExtractedField:
    """Extract chief complaints from text."""
    field = ExtractedField()
    # Look for "CHIEF COMPLAINTS:" section
    matches = re.findall(r"CHIEF COMPLAINTS[:\n](.+?)(?=CONDITION|DIAGNOSIS|INVESTIGATION|TREATMENT|$)", text, re.IGNORECASE | re.DOTALL)
    if matches:
        value = matches[0].strip()
        field.value = value
        field.status = "confirmed"
    # Also try "Chief Complaint" singular
    if field.status == "missing":
        matches2 = re.findall(r"Chief Complaint[:\n](.+?)(?=[\n\s]*(?:Condition|Diagnosis|Investigation|Treatment|$))", text, re.IGNORECASE | re.DOTALL)
        if matches2:
            value = matches2[0].strip()
            field.value = value
            field.status = "confirmed"
    return field


def extract_condition_at_discharge(text: str) -> ExtractedField:
    """Extract condition at time of discharge from text."""
    field = ExtractedField()
    matches = re.findall(r"CONDITION AT TIME OF DISCHARGE[:\n](.+?)(?=DIAGNOSIS|INVESTIGATION|TREATMENT|$)", text, re.IGNORECASE | re.DOTALL)
    if matches:
        value = matches[0].strip()
        field.value = value
        field.status = "confirmed"
    # Also try "Condition at discharge"
    if field.status == "missing":
        matches2 = re.findall(r"Condition at Discharge[:\n](.+?)(?=[\n\s]*(?:Diagnosis|Investigation|Treatment|$))", text, re.IGNORECASE | re.DOTALL)
        if matches2:
            value = matches2[0].strip()
            field.value = value
            field.status = "confirmed"
    return field


def extract_diagnosis(text: str) -> ExtractedField:
    """Extract diagnosis from text."""
    text = _text_before_test_objectives(text)
    for label in (
        r"(?:final\s+diagnosis|diagnosis\s+at\s+discharge|discharge\s+diagnosis)",
        r"diagnosis",
    ):
        source = _find_explicit_heading_in_text(text, label)
        if source:
            provisional = _provisional_diagnosis(source[0])
            if provisional:
                return _field_from_text_value(provisional[0])
            return _field_from_text_value(_clean_text(source[0]).rstrip(".;"))

    final_prose = re.search(
        r"\bfinal\s+diagnosis\s+(?:was|is|of)\s+([^.!?;]+)",
        text,
        re.IGNORECASE,
    )
    if final_prose:
        return _field_from_text_value(_clean_text(final_prose.group(1)).rstrip(" ,:-"))

    provisional = _provisional_diagnosis(text)
    if provisional:
        return ExtractedField(
            value=provisional[0],
            status="uncertain",
            warnings=["Provisional diagnosis; no final diagnosis was identified."],
        )
    return ExtractedField()


def _find_explicit_heading_in_text(
    text: str,
    labels: str,
) -> tuple[str, str] | None:
    lines = text.splitlines()
    for index, line in enumerate(lines):
        cleaned = _clean_text(line)
        if re.fullmatch(labels, cleaned, re.IGNORECASE):
            following = next(
                (candidate.strip() for candidate in lines[index + 1 :] if candidate.strip()),
                "",
            )
            if following and not _KNOWN_LABEL_LINE.fullmatch(_clean_text(following)):
                return following, f"{line.strip()}\n{following}"
            continue
        inline = re.match(
            rf"^(?:{labels})\s*(?::|：|[-–])\s*(?P<value>.+?)\s*$",
            cleaned,
            re.IGNORECASE,
        )
        if inline:
            return inline.group("value"), line.strip()
    return None


def _find_explicit_heading_on_page(
    page: PageExtraction,
    labels: str,
) -> _SourceValue | None:
    for line in _clinical_layout_lines(page):
        for index, span in enumerate(line):
            cleaned = _clean_text(span.text)
            if re.fullmatch(labels, cleaned, re.IGNORECASE):
                following = next(
                    (
                        candidate
                        for candidate in line[index + 1 :]
                        if candidate.x > span.x and _clean_text(candidate.text)
                    ),
                    None,
                )
                if following:
                    return _SourceValue(
                        _clean_text(following.text),
                        f"{span.text.strip()}\n{following.text.strip()}",
                        page,
                    )
                continue
            inline = re.match(
                rf"^(?:{labels})\s*(?::|：|[-–])\s*(?P<value>.+?)\s*$",
                cleaned,
                re.IGNORECASE,
            )
            if inline:
                return _SourceValue(inline.group("value"), span.text.strip(), page)
    text_match = _find_explicit_heading_in_text(
        _text_before_test_objectives(page.text),
        labels,
    )
    if text_match:
        return _SourceValue(text_match[0], text_match[1], page)
    return None


_PROVISIONAL_DIAGNOSIS = re.compile(
    r"\b(?:provisional|working|suspected|probable)\s+diagnosis"
    r"(?:\s+of|\s+was|\s+is|[:\-])\s*(?P<value>[^.!?;]+)",
    re.IGNORECASE | re.DOTALL,
)


def _provisional_diagnosis(text: str) -> tuple[str, str] | None:
    match = _PROVISIONAL_DIAGNOSIS.search(text)
    if not match:
        return None
    value = _clean_text(match.group("value"))
    value = re.sub(
        r"\s+(?:for|in)\s+(?:this|the)\s+(?:simulated|fictional|test)\s+"
        r"(?:case|scenario|record)\b.*$",
        "",
        value,
        flags=re.IGNORECASE,
    ).strip(" ,:-")
    if not value:
        return None
    return value, match.group(0)


def _note_provisional_diagnosis(
    field: ExtractedField,
    pages: list[PageExtraction],
) -> ExtractedField:
    if not field.value:
        return field
    for page in pages:
        provisional = _provisional_diagnosis(
            _text_before_test_objectives(page.text)
        )
        if (
            provisional
            and _clean_text(provisional[0]).casefold()
            != _clean_text(field.value).casefold()
        ):
            field.warnings.append(
                "A provisional diagnosis was also documented; the mapped value is from a final diagnosis."
            )
            break
    return field


def _diagnosis_from_pages(pages: list[PageExtraction]) -> ExtractedField:
    final_labels = (
        r"(?:final\s+diagnosis|diagnosis\s+at\s+discharge|discharge\s+diagnosis)"
    )
    provisional_candidate: tuple[str, _SourceValue] | None = None

    for page in pages:
        source = _find_explicit_heading_on_page(page, final_labels)
        if source:
            provisional = _provisional_diagnosis(source.value)
            if provisional:
                provisional_candidate = (provisional[0], source)
                continue
            return _note_provisional_diagnosis(
                _field_from_source(source, _clean_text(source.value).rstrip(".;")),
                pages,
            )

        final_prose = re.search(
            r"\bfinal\s+diagnosis\s+(?:was|is|of)\s+([^.!?;]+)",
            _text_before_test_objectives(page.text),
            re.IGNORECASE,
        )
        if final_prose:
            value = _clean_text(final_prose.group(1)).rstrip(" ,:-")
            source = _SourceValue(final_prose.group(0), final_prose.group(0), page)
            return _note_provisional_diagnosis(
                _field_from_source(source, value),
                pages,
            )

    for page in pages:
        source = _find_explicit_heading_on_page(page, r"diagnosis")
        if source:
            provisional = _provisional_diagnosis(source.value)
            if provisional:
                provisional_candidate = (provisional[0], source)
                continue
            return _field_from_source(source, _clean_text(source.value).rstrip(".;"))

    for page in pages:
        provisional = _provisional_diagnosis(
            _text_before_test_objectives(page.text)
        )
        if provisional:
            source = _SourceValue(provisional[0], provisional[1], page)
            return _field_from_source(
                source,
                provisional[0],
                status="uncertain",
                warning="Provisional diagnosis; no final diagnosis was identified.",
            )

    if provisional_candidate:
        value, source = provisional_candidate
        return _field_from_source(
            source,
            value,
            status="uncertain",
            warning="Provisional diagnosis; no final diagnosis was identified.",
        )
    return ExtractedField()


def extract_investigation(text: str) -> ExtractedField:
    """Extract investigation from text."""
    field = ExtractedField()
    matches = re.findall(r"INVESTIGATION[:\n](.+?)(?=TREATMENT|INVESTIGATION ADVISED|FOLLOW|$)", text, re.IGNORECASE | re.DOTALL)
    if matches:
        value = matches[0].strip()
        field.value = value
        field.status = "confirmed"
    return field


def extract_treatment_given(text: str) -> list[MedicationRow]:
    """Extract treatment/medications given from text."""
    return _extract_bounded_medication_lines(
        text,
        r"(?:treatment\s+given|medication\s+administration\s+record)",
        r"(?:treatment\s+advised|discharge\s+medication(?:s|\s+list)?|follow[\s-]*up)",
    )


def extract_treatment_advised(text: str) -> list[MedicationRow]:
    """Extract treatment advised/medications from text (page 2)."""
    return _extract_bounded_medication_lines(
        text,
        r"(?:treatment\s+advised|discharge\s+medication(?:s|\s+list)?)",
        r"(?:treatment\s+given|follow[\s-]*up|advice\s+at\s+discharge)",
    )


_MEDICATION_SECTION_HEADING = re.compile(
    r"^\s*(?:\d{1,2}[.)]\s*)?(?:(?:simulated|fictional)\s+)?"
    r"(?P<heading>treatment\s+given|medication\s+administration\s+record|"
    r"medication\s+administered|treatment\s+advised|"
    r"discharge\s+medication(?:s|\s+list)?)"
    r"(?:\s*\([^)]*\))?\s*[:\-]?\s*$",
    re.IGNORECASE | re.MULTILINE,
)


_MEDICATION_LINE = re.compile(
    r"^\s*(?:\d+[.)]\s*)?(?P<medicine>"
    r"(?:(?:tab(?:let)?|cap(?:sule)?|syr(?:up)?|inj(?:ection)?|"
    r"drop(?:s)?|susp(?:ension)?)\.?\s+)?"
    r"[A-Za-z][A-Za-z0-9 .()+/-]{1,70}?)\s+"
    r"(?P<strength>\d+(?:\.\d+)?\s*(?:mg|mcg|g|ml|iu|units?\b|%(?=\s|$)))"
    r"(?P<remainder>.*)$",
    re.IGNORECASE,
)


def _extract_bounded_medication_lines(
    text: str,
    start_headings: str,
    stop_headings: str,
) -> list[MedicationRow]:
    lines = text.splitlines()
    medications: list[MedicationRow] = []
    section_started = False
    for line in lines:
        cleaned = line.strip()
        heading = _MEDICATION_SECTION_HEADING.fullmatch(cleaned)
        if not section_started:
            if heading and re.search(
                start_headings,
                heading.group("heading"),
                re.IGNORECASE,
            ):
                section_started = True
            continue
        if re.match(r"^\s*\d{1,2}[.)]\s+", line) or (
            heading
            and re.search(
                stop_headings,
                heading.group("heading"),
                re.IGNORECASE,
            )
        ):
            break
        if ";" in cleaned:
            continue
        match = _MEDICATION_LINE.match(cleaned)
        if not match:
            continue
        medicine = _clean_text(f"{match.group('medicine')} {match.group('strength')}")
        remainder = match.group("remainder").strip(" \t:—–-")
        form_match = re.match(
            r"^(?:tablet|capsule|syrup|injection|infusion|suspension)\b",
            remainder,
            re.IGNORECASE,
        )
        if form_match:
            medicine = f"{medicine} {form_match.group(0)}"
            remainder = remainder[form_match.end() :].strip(" \t:—–-")
        route_match = re.search(
            r"\b(oral(?:ly)?|intravenous|intramuscular|subcutaneous|topical|"
            r"inhaled|rectal|sublingual|PO|IV|IM|SC)\b",
            remainder,
            re.IGNORECASE,
        )
        medications.append(
            MedicationRow(
                medicine=ExtractedField(value=medicine, status="confirmed"),
                route=(
                    ExtractedField(value=route_match.group(1), status="confirmed")
                    if route_match
                    else ExtractedField()
                ),
                instructions=(
                    ExtractedField(value=remainder, status="confirmed")
                    if remainder
                    else ExtractedField()
                ),
            )
        )
    return medications


def _medication_header_role(text: str) -> str | None:
    value = _clean_text(text).lower().strip(" :")
    if re.search(r"\b(?:s\.?\s*no\.?|serial(?:\s+(?:no\.?|number))?)\b", value):
        return "serial_number"
    if re.search(r"\b(?:medicine|medication|drug)\b", value):
        return "medicine"
    if "dose" in value and "route" in value:
        return "dose_route"
    if re.search(r"\b(?:route|administration route)\b", value):
        return "route"
    if re.search(r"\b(?:frequency|freq\.?|schedule)\b", value):
        return "frequency"
    if re.search(r"\b(?:duration|days)\b", value):
        return "duration"
    if re.search(r"\b(?:instruction|directions?)\b", value):
        return "instructions"
    if re.search(r"\b(?:m(?:orning)?\s*qty|m[- ]?qty)\b", value):
        return "m_qty"
    if re.search(r"\b(?:a(?:fternoon)?\s*qty|a[- ]?qty)\b", value):
        return "a_qty"
    if re.search(r"\b(?:e(?:vening)?\s*qty|e[- ]?qty)\b", value):
        return "e_qty"
    if re.search(r"\b(?:n(?:ight)?\s*qty|n[- ]?qty)\b", value):
        return "n_qty"
    if re.search(r"\b(?:af/?bf|before/after food)\b", value):
        return "af_bf"
    if re.search(r"\b(?:dose|dosage|strength)\b", value):
        return "dose"
    return None


def _medication_header(
    line: list[NativeTextSpan],
) -> dict[str, NativeTextSpan] | None:
    roles: dict[str, NativeTextSpan] = {}
    for span in line:
        role = _medication_header_role(span.text)
        if role and role not in roles:
            roles[role] = span
    if "medicine" not in roles or len(roles) < 2:
        return None
    return roles


def _medication_table_category(
    result: DocumentExtractionResult,
    page_index: int,
    header: dict[str, NativeTextSpan],
) -> str | None:
    page = result.pages[page_index]
    medicine_header = header["medicine"].text.strip()
    header_index = page.text.lower().find(medicine_header.lower())
    if header_index < 0:
        header_index = len(page.text)
    preceding = "\n".join(
        prior_page.text for prior_page in result.pages[:page_index]
    ) + "\n" + page.text[:header_index]
    markers = list(_MEDICATION_SECTION_HEADING.finditer(preceding))
    if not markers:
        return None
    marker = markers[-1].group("heading").lower()
    return (
        "given"
        if marker
        in {"treatment given", "medication administration record", "medication administered"}
        else "advised"
    )


def _cell_field(
    value: str | None,
    page: PageExtraction,
    source_text: str | list[str] | None = None,
    header_text: str | None = None,
) -> ExtractedField:
    if not value:
        return ExtractedField()
    evidence_texts: list[str] = []
    if isinstance(source_text, str):
        evidence_texts.append(source_text)
    elif source_text:
        evidence_texts.extend(source_text)
    if header_text:
        evidence_texts.append(header_text)
    return ExtractedField(
        value=value,
        status="confirmed",
        evidence=[
            Evidence(
                source_page=page.page_number,
                source_text=text.strip(),
                confidence=100,
                extraction_method="ocr" if page.ocr_applied else "native",
            )
            for text in evidence_texts or [value]
        ],
    )


def _rows_from_medication_table(
    page: PageExtraction,
    lines: list[list[NativeTextSpan]],
    header_index: int,
    columns: dict[str, NativeTextSpan],
) -> list[MedicationRow]:
    anchors = sorted(columns.items(), key=lambda item: item[1].x)
    min_x = anchors[0][1].x
    max_x = anchors[-1][1].x
    rows: list[MedicationRow] = []

    for line in lines[header_index + 1 :]:
        if _medication_header(line):
            break
        values: dict[str, list[str]] = {}
        sources: dict[str, list[str]] = {}
        for span in line:
            if span.x < min_x - 4 or span.x > max_x + 8:
                continue
            role, _anchor = min(anchors, key=lambda item: abs(item[1].x - span.x))
            text = span.text.strip()
            if text:
                values.setdefault(role, []).append(_clean_text(text))
                sources.setdefault(role, []).append(text)
        if "medicine" not in values:
            line_text = _clean_text(" ".join(span.text for span in line))
            if re.match(r"^\d{1,2}[.)]\s+", line_text):
                break
            continue
        if not any(role != "medicine" for role in values):
            break

        cell_values = {
            role: " ".join(parts).strip()
            for role, parts in values.items()
        }
        cell_sources = sources
        medicine = cell_values.get("medicine")
        route_source = cell_values.get("route") or cell_values.get("dose_route")
        route_match = (
            re.search(
                r"\b(oral(?:ly)?|intravenous|intramuscular|subcutaneous|topical|"
                r"inhaled|rectal|sublingual|PO|IV|IM|SC)\b",
                route_source,
                re.IGNORECASE,
            )
            if route_source
            else None
        )
        route_header = columns.get("route") or columns.get("dose_route")
        instruction_roles = ("dose_route", "dose", "frequency", "instructions")
        instruction_values = [
            f"{_clean_text(columns[role].text)}: {cell_values[role]}"
            for role in instruction_roles
            if cell_values.get(role)
        ]
        instruction_sources: list[str] = []
        for role in instruction_roles:
            if not cell_sources.get(role):
                continue
            instruction_sources.extend(cell_sources[role])
            instruction_sources.append(columns[role].text)
        instruction_field = ExtractedField()
        if instruction_values:
            instruction_field = ExtractedField(
                value="; ".join(instruction_values),
                status="confirmed",
                evidence=[
                    Evidence(
                        source_page=page.page_number,
                        source_text=source,
                        confidence=100,
                        extraction_method="ocr" if page.ocr_applied else "native",
                    )
                    for source in instruction_sources
                ],
            )

        rows.append(
            MedicationRow(
                serial_number=_cell_field(
                    cell_values.get("serial_number"),
                    page,
                    cell_sources.get("serial_number"),
                    columns["serial_number"].text if "serial_number" in columns else None,
                ),
                medicine=_cell_field(
                    medicine,
                    page,
                    cell_sources.get("medicine"),
                    columns["medicine"].text,
                ),
                route=_cell_field(
                    route_match.group(1) if route_match else None,
                    page,
                    cell_sources.get("route") or cell_sources.get("dose_route"),
                    route_header.text if route_match and route_header else None,
                ),
                m_qty=_cell_field(
                    cell_values.get("m_qty"),
                    page,
                    cell_sources.get("m_qty"),
                    columns["m_qty"].text if "m_qty" in columns else None,
                ),
                a_qty=_cell_field(
                    cell_values.get("a_qty"),
                    page,
                    cell_sources.get("a_qty"),
                    columns["a_qty"].text if "a_qty" in columns else None,
                ),
                e_qty=_cell_field(
                    cell_values.get("e_qty"),
                    page,
                    cell_sources.get("e_qty"),
                    columns["e_qty"].text if "e_qty" in columns else None,
                ),
                n_qty=_cell_field(
                    cell_values.get("n_qty"),
                    page,
                    cell_sources.get("n_qty"),
                    columns["n_qty"].text if "n_qty" in columns else None,
                ),
                af_bf=_cell_field(
                    cell_values.get("af_bf"),
                    page,
                    cell_sources.get("af_bf"),
                    columns["af_bf"].text if "af_bf" in columns else None,
                ),
                duration=_cell_field(
                    cell_values.get("duration"),
                    page,
                    cell_sources.get("duration"),
                    columns["duration"].text if "duration" in columns else None,
                ),
                instructions=instruction_field,
            )
        )
    return rows


def _extract_medication_tables(
    result: DocumentExtractionResult,
) -> tuple[list[MedicationRow], list[MedicationRow]]:
    treatment_given: list[MedicationRow] = []
    treatment_advised: list[MedicationRow] = []
    for page_index, page in enumerate(result.pages):
        lines = _layout_lines(page)
        for line_index, line in enumerate(lines):
            columns = _medication_header(line)
            if not columns:
                continue
            category = _medication_table_category(result, page_index, columns)
            if category is None:
                continue
            rows = _rows_from_medication_table(page, lines, line_index, columns)
            if category == "given":
                treatment_given.extend(rows)
            else:
                treatment_advised.extend(rows)
    return treatment_given, treatment_advised


def _extract_discharge_medication_list(
    result: DocumentExtractionResult,
) -> list[MedicationRow]:
    rows: list[MedicationRow] = []
    section_pattern = re.compile(
        r"^\s*(?:\d{1,2}[.)]\s*)?discharge\s+medication(?:s|\s+list)\b"
        r"[^\n]*\n(?P<body>.*?)(?=^\s*\d{1,2}[.)]\s+|\Z)",
        re.IGNORECASE | re.MULTILINE | re.DOTALL,
    )
    for page in result.pages:
        section = section_pattern.search(page.text)
        if not section:
            continue
        heading_end = page.text.find("\n", section.start())
        section_heading = page.text[
            section.start() : heading_end if heading_end >= 0 else section.end()
        ].strip()
        for raw_item in section.group("body").split(";"):
            raw_item = raw_item.strip()
            if not raw_item:
                continue
            source_parts = re.split(
                r"(?<=[.!?])\s+(?=[A-Z])",
                raw_item,
                maxsplit=1,
            )
            support = source_parts[0].strip()
            item = _clean_text(support)
            match = re.match(
                r"(?P<medicine>.+?)\s+[—–]\s+(?P<instructions>.+)$",
                item,
            )
            if not match:
                continue
            medicine = _clean_text(match.group("medicine"))
            instructions = _clean_text(match.group("instructions"))
            if not re.search(
                r"\d+(?:\.\d+)?\s*(?:mg|mcg|g|ml|iu|units?\b|%(?=\s|$))",
                medicine,
                re.IGNORECASE,
            ):
                continue
            route_match = re.search(
                r"\b(oral(?:ly)?|intravenous|intramuscular|subcutaneous|topical|"
                r"inhaled|rectal|sublingual|PO|IV|IM|SC)\b",
                instructions,
                re.IGNORECASE,
            )
            rows.append(
                MedicationRow(
                    medicine=_cell_field(
                        medicine,
                        page,
                        support,
                        section_heading,
                    ),
                    route=_cell_field(
                        route_match.group(1) if route_match else None,
                        page,
                        support,
                        section_heading,
                    ),
                    instructions=_cell_field(
                        instructions,
                        page,
                        support,
                        section_heading,
                    ),
                )
            )
    return rows


def extract_follow_up_date(text: str) -> ExtractedField:
    """Extract follow-up date from text."""
    field = ExtractedField()
    matches = re.findall(r"FOLLOW UP DATE[:\s]+(\d{1,2}[/\-]\d{1,2}[/\-]\d{2,4})", text)
    if matches:
        value = matches[0]
        field.value = value
        field.status = "confirmed"
    return field


def extract_advice_on_follow_up(text: str) -> ExtractedField:
    """Extract advice on follow-up from text."""
    field = ExtractedField()
    matches = re.findall(r"ADVICE ON FOLLOW UP[:\n](.+?)(?=ADVICE AT DISCHARGE|INVESTIGATION ADVISED|$)", text, re.IGNORECASE | re.DOTALL)
    if matches:
        value = matches[0].strip()
        field.value = value
        field.status = "confirmed"
        return field

    section = re.search(
        r"(?im)^\s*(?:\d{1,2}[.)]\s*)?follow[\s-]?up(?:\s+plan)?\s*$"
        r"\n\s*(?P<instruction>(?:review|return|contact|attend)\b[^\n]+)",
        text,
    )
    if section:
        split_result = re.split(
            r"\breturn precautions\b",
            section.group("instruction"),
            maxsplit=1,
            flags=re.IGNORECASE,
        )
        instruction_text = split_result[0].strip()
        return_precautions_text = split_result[1].strip() if len(split_result) > 1 else ""
        if return_precautions_text:
            field.value = f"{instruction_text}. Return precautions: {return_precautions_text}"
        elif instruction_text:
            field.value = instruction_text
        else:
            field.value = ""
        field.status = "confirmed"
    return field


def extract_investigation_advised_on_fu(text: str) -> ExtractedField:
    """Extract investigation advised on follow-up from text."""
    field = ExtractedField()
    matches = re.findall(r"INVESTIGATION ADVISED ON F/U[:\n](.+?)(?=ADVICE AT DISCHARGE|EMERGENCY|$)", text, re.IGNORECASE | re.DOTALL)
    if matches:
        value = matches[0].strip()
        field.value = value
        field.status = "confirmed"
    return field


def extract_advice_at_discharge(text: str) -> ExtractedField:
    """Extract advice at discharge from text."""
    field = ExtractedField()
    matches = re.findall(r"ADVICE AT DISCHARGE[:\n](.+?)(?=EMERGENCY|DISCHARGE SUMMARY|FINALIZED|$)", text, re.IGNORECASE | re.DOTALL)
    if matches:
        value = matches[0].strip()
        field.value = value
        field.status = "confirmed"
    return field


def extract_discharge_summary_finalized_by(text: str) -> ExtractedField:
    """Extract discharge summary finalized by from text."""
    field = ExtractedField()
    matches = re.findall(r"DISCHARGE SUMMARY FINALIZED BY[:\n](.+?)(?:\n|$)", text, re.IGNORECASE)
    if matches:
        value = matches[0].strip()
        field.value = value
        field.status = "confirmed"
    return field


def extract_emergency_instructions(text: str) -> ExtractedField:
    """Extract emergency instructions from text."""
    field = ExtractedField()
    matches = re.findall(r"EMERGENCY MEDICAL ATTENTION[:\n](.+?)(?=EMERGENCY CONTACT|$)", text, re.IGNORECASE | re.DOTALL)
    if matches:
        value = matches[0].strip()
        field.value = value
        field.status = "confirmed"
    return field


def extract_emergency_contact(text: str) -> ExtractedField:
    """Extract emergency contact from text."""
    field = ExtractedField()
    matches = re.findall(r"EMERGENCY CONTACT[:\s]+(\S+)", text)
    if matches:
        value = matches[0]
        field.value = value
        field.status = "confirmed"
    # Also try phone number pattern (Indian format: 9 followed by 9 digits)
    if field.status == "missing":
        matches2 = re.findall(r"9\d{9}", text)
        if matches2:
            value = matches2[0]
            field.value = value
            field.status = "confirmed"
    return field


def extract_hindi_instructions(text: str) -> ExtractedField:
    """Extract Hindi instructions from text."""
    field = ExtractedField()
    # Look for Hindi text or "निर्देश"
    if re.search(r'[\u0900-\u097F]', text):
        # Has Hindi characters
        matches = re.findall(r"निर्देश[:\n](.+?)(?=$)", text, re.DOTALL)
        if matches:
            value = matches[0].strip()
            field.value = value
            field.status = "confirmed"
    return field


def _attach_exact_evidence(field: ExtractedField, pages: list[PageExtraction]) -> None:
    if not field.value or field.evidence:
        return
    for page in pages:
        match = re.search(re.escape(field.value.strip()), page.text, re.IGNORECASE)
        if not match:
            continue
        field.evidence.append(
            Evidence(
                source_page=page.page_number,
                source_text=page.text[match.start() : match.end()],
                confidence=100,
                extraction_method="ocr" if page.ocr_applied else "native",
            )
        )
        return


def _attach_medication_evidence(
    rows: list[MedicationRow],
    pages: list[PageExtraction],
) -> None:
    for row in rows:
        for field in (
            row.serial_number,
            row.medicine,
            row.route,
            row.m_qty,
            row.a_qty,
            row.e_qty,
            row.n_qty,
            row.af_bf,
            row.duration,
            row.instructions,
        ):
            _attach_exact_evidence(field, pages)


@measure_operation("document_processing.extraction_mapping")
def map_extraction_result(result: DocumentExtractionResult) -> DischargeSummaryExtraction:
    """Map a DocumentExtractionResult to a DischargeSummaryExtraction schema.
    """

    pages = result.pages
    if pages:
        combined_text = "\n\n--- Page Break ---\n\n".join(
            _text_before_test_objectives(page.text) for page in pages
        )
    else:
        combined_text = _text_before_test_objectives(result.full_text)

    uhid_source = _find_label_value(
        pages,
        r"(?:u\.?\s*h\.?\s*i\.?\s*d\.?)",
    )
    if uhid_source is None:
        uhid_source = _find_label_value(
            pages,
            r"patient\s+(?:number|id|identifier)",
        )
    uhid = (
        _field_from_source(uhid_source, _clean_text(uhid_source.value))
        if uhid_source
        else extract_uhid(combined_text)
    )

    ipd_number = extract_ipd_number(combined_text)
    patient_name_source = _find_label_value(
        pages,
        r"(?:patient\s+name|name\s+of\s+patient)",
    )
    patient_name = (
        _field_from_source(patient_name_source, _clean_text(patient_name_source.value))
        if patient_name_source
        else extract_patient_name(combined_text)
    )
    address = extract_address(combined_text)

    age_source = _find_label_value(
        pages,
        r"(?:patient\s+age|age(?:\s*/\s*sex)?)",
    )
    age_value, sex_value = (
        _extract_age_and_sex(age_source.value)
        if age_source
        else (None, None)
    )
    age = (
        _field_from_source(age_source, age_value)
        if age_value
        else extract_age(combined_text)
    )
    gender_source = age_source if sex_value else _find_label_value(
        pages,
        r"(?:gender|sex)",
    )
    if not sex_value and gender_source:
        _, sex_value = _extract_age_and_sex(gender_source.value)
    gender = (
        _field_from_source(gender_source, sex_value)
        if sex_value
        else extract_gender(combined_text)
    )

    treating_consultant = extract_treating_consultant(combined_text)
    referring_doctor = extract_referring_doctor(combined_text)
    tpa = extract_tpa(combined_text)
    insurance = extract_insurance(combined_text)

    admission_source = _find_label_value(
        pages,
        r"(?:admission\s+date|admitted\s+on)",
    )
    admission_date_value, admission_time_value = (
        _parse_date_time(admission_source.value)
        if admission_source
        else (None, None)
    )
    admission_date = (
        _field_from_source(admission_source, admission_date_value)
        if admission_date_value
        else extract_admission_date(combined_text)
    )
    admission_time = _field_from_source(admission_source, admission_time_value)

    discharge_source = _find_label_value(
        pages,
        r"(?:discharge\s+date|discharged\s+on)",
    )
    discharge_date_value, discharge_time_value = (
        _parse_date_time(discharge_source.value)
        if discharge_source
        else (None, None)
    )
    discharge_date = (
        _field_from_source(discharge_source, discharge_date_value)
        if discharge_date_value
        else extract_discharge_date(combined_text)
    )
    discharge_time = _field_from_source(discharge_source, discharge_time_value)

    chief_complaints = extract_chief_complaints(combined_text)
    condition_at_discharge = extract_condition_at_discharge(combined_text)
    diagnosis = _diagnosis_from_pages(pages) if pages else extract_diagnosis(combined_text)
    investigation = extract_investigation(combined_text)

    treatment_given, treatment_advised = _extract_medication_tables(result)
    if not treatment_given:
        treatment_given = extract_treatment_given(combined_text)
    if not treatment_advised:
        treatment_advised = _extract_discharge_medication_list(result)
    if not treatment_advised:
        treatment_advised = extract_treatment_advised(combined_text)
    _attach_medication_evidence(treatment_given, pages)
    _attach_medication_evidence(treatment_advised, pages)

    page1_patient_details = PatientDetails(
        uhid=uhid,
        ipd_number=ipd_number,
        patient_name=patient_name,
        address=address,
        age=age,
        gender=gender,
        treating_consultant=treating_consultant,
        referring_doctor=referring_doctor,
        tpa=tpa,
        insurance=insurance,
        admission_date=admission_date,
        admission_time=admission_time,
        discharge_date=discharge_date,
        discharge_time=discharge_time,
    )

    page1_clinical_summary = ClinicalSummary(
        chief_complaints=chief_complaints,
        condition_at_discharge=condition_at_discharge,
        diagnosis=diagnosis,
        investigation=investigation,
        treatment_given=treatment_given,
    )

    page1_data = Page1Data(
        patient_details=page1_patient_details,
        clinical_summary=page1_clinical_summary,
    )

    follow_up_date = extract_follow_up_date(combined_text)
    advice_on_follow_up = extract_advice_on_follow_up(combined_text)
    investigation_advised_on_fu = extract_investigation_advised_on_fu(combined_text)
    advice_at_discharge = extract_advice_at_discharge(combined_text)
    discharge_summary_finalized_by = extract_discharge_summary_finalized_by(combined_text)
    emergency_instructions = extract_emergency_instructions(combined_text)
    emergency_contact = extract_emergency_contact(combined_text)
    hindi_instructions = extract_hindi_instructions(combined_text)

    page2_fields = (
        follow_up_date,
        advice_on_follow_up,
        investigation_advised_on_fu,
        advice_at_discharge,
        discharge_summary_finalized_by,
        emergency_instructions,
        emergency_contact,
        hindi_instructions,
    )
    for field in page2_fields:
        _attach_exact_evidence(field, pages)

    page2_data = Page2Data(
        treatment_advised=treatment_advised,
        follow_up_date=follow_up_date,
        advice_on_follow_up=advice_on_follow_up,
        investigation_advised_on_fu=investigation_advised_on_fu,
        advice_at_discharge=advice_at_discharge,
        discharge_summary_finalized_by=discharge_summary_finalized_by,
        emergency_instructions=emergency_instructions,
        emergency_contact=emergency_contact,
        hindi_instructions=hindi_instructions,
    )

    for field in (
        ipd_number,
        address,
        treating_consultant,
        referring_doctor,
        tpa,
        insurance,
        chief_complaints,
        condition_at_discharge,
        investigation,
    ):
        _attach_exact_evidence(field, pages)

    extraction = DischargeSummaryExtraction(
        source_document_pages=result.page_count,
        extraction_timestamp=datetime.now(timezone.utc),
        extraction_model="pyMuPDF_Tesseract",
        page1=page1_data,
        page2=page2_data,
        page3=Page3Data(),
        global_warnings=["Extraction performed via deterministic Python mapper"],
        missing_critical_fields=[],
    )

    critical_missing = []
    if page1_patient_details.patient_name.status == "missing":
        critical_missing.append("patient name")
    if page1_patient_details.uhid.status == "missing":
        critical_missing.append("UHID")
    if page1_patient_details.ipd_number.status == "missing":
        critical_missing.append("IPD number")
    if admission_date.status == "missing":
        critical_missing.append("admission date")
    if discharge_date.status == "missing":
        critical_missing.append("discharge date")
    if diagnosis.status == "missing":
        critical_missing.append("diagnosis")
    if not treatment_given and not treatment_advised:
        critical_missing.append("medications")
    extraction.missing_critical_fields = critical_missing
    return extraction


def create_extraction_from_result(result: DocumentExtractionResult) -> DischargeSummaryExtraction:
    """Create a DischargeSummaryExtraction from a DocumentExtractionResult.
    
    This is the main entry point for mapping extraction results to the
    structured schema used by the pipeline.
    """
    return map_extraction_result(result)
