"""Anthropic Claude Sonnet direct API integration for document extraction.

Uses the official Anthropic SDK with document/image input capabilities.
Reads API key from environment, never hardcodes or logs secrets.

Anthropic SDK is lazily imported so this module can be used without
the anthropic package installed (e.g. Python-first workflow).
"""

from __future__ import annotations

import base64
import json
import os
import time
from typing import Any
from uuid import UUID

import httpx

from app.core.config import settings
from app.services.ai.extraction_schema import (
    DischargeSummaryExtraction,
    ExtractionStatus,
    Evidence,
    ExtractedField,
    MedicationRow,
    Page1Data,
    Page2Data,
    Page3Data,
    PatientDetails,
    ClinicalSummary,
)
from app.services.ai.ocr_interface import OcrServiceInterface


class AnthropicExtractionError(Exception):
    """Raised when Anthropic extraction fails after all retries."""


class AnthropicExtractor:
    """Extracts structured discharge summary data using Anthropic Claude Sonnet.

    Supports:
    - Text-based PDFs (via extracted text)
    - Scanned PDFs (via page images sent to Anthropic)
    - Multi-page documents
    - Structured JSON output matching extraction_schema.py

    The Anthropic SDK is imported lazily to allow import without the
    anthropic package installed.
    """

    def __init__(
        self,
        api_key: str | None = None,
        model: str | None = None,
        timeout_seconds: int = 120,
        max_retries: int = 3,
        ocr_service: OcrServiceInterface | None = None,
    ) -> None:
        self._api_key = api_key or settings.AI_ANTHROPIC_API_KEY or os.getenv("ANTHROPIC_API_KEY")
        self._model = model or "claude-3-5-sonnet-20241022"  # Sonnet 3.5
        self._timeout = timeout_seconds
        self._max_retries = max_retries
        self._ocr_service = ocr_service
        # _client is lazily initialized on first use
        self._client = None

    def _ensure_client(self) -> Anthropic:
        """Lazily import and create the Anthropic client."""
        if self._client is not None:
            return self._client
        try:
            from anthropic import Anthropic  # type: ignore
        except ImportError:
            raise AnthropicExtractionError(
                "Anthropic SDK not installed. "
                "Install with: pip install anthropic, or use the Python-first workflow."
            )
        api_key = self._api_key or settings.AI_ANTHROPIC_API_KEY or os.getenv("ANTHROPIC_API_KEY")
        if not api_key:
            raise AnthropicExtractionError(
                "Anthropic API key not configured. Set AI_ANTHROPIC_API_KEY or ANTHROPIC_API_KEY."
            )
        self._client = Anthropic(
            api_key=api_key,
            timeout=httpx.Timeout(self._timeout),
            max_retries=0,  # We handle retries ourselves
        )
        return self._client

    def extract_from_pdf(
        self,
        *,
        upload_id: UUID,
        filename: str,
        pdf_bytes: bytes,
        document_page_texts: dict[int, str] | None = None,
    ) -> DischargeSummaryExtraction:
        """Extract discharge summary data from a PDF document.

        Args:
            upload_id: Upload identifier for tracking
            filename: Original filename
            pdf_bytes: Raw PDF bytes
            document_page_texts: Optional pre-extracted text per page (page_num -> text)

        Returns:
            Structured extraction matching the 3-page hospital template
        """
        # Determine if we have text or need to use images
        has_text = document_page_texts and any(t.strip() for t in document_page_texts.values())

        if has_text:
            return self._extract_from_text(upload_id, filename, document_page_texts)
        else:
            return self._extract_from_images(upload_id, filename, pdf_bytes)

    def _extract_from_text(
        self,
        upload_id: UUID,
        filename: str,
        page_texts: dict[int, str],
    ) -> DischargeSummaryExtraction:
        """Extract using text content from PDF pages."""
        # Build combined text with page markers
        text_parts = []
        for page_num in sorted(page_texts.keys()):
            text = page_texts[page_num].strip()
            if text:
                text_parts.append(f"=== PAGE {page_num} ===\n{text}")

        combined_text = "\n\n".join(text_parts) if text_parts else ""

        if not combined_text:
            return self._empty_extraction(upload_id, filename, len(page_texts), "No extractable text in PDF")

        prompt = self._build_extraction_prompt(combined_text, len(page_texts))
        return self._call_anthropic_and_parse(upload_id, filename, len(page_texts), prompt, "text")

    def _extract_from_images(
        self,
        upload_id: UUID,
        filename: str,
        pdf_bytes: bytes,
    ) -> DischargeSummaryExtraction:
        """Extract by sending page images to Anthropic (for scanned PDFs)."""
        # Convert PDF pages to images
        page_images = self._pdf_to_images(pdf_bytes)
        if not page_images:
            return self._empty_extraction(upload_id, filename, 0, "Failed to render PDF pages as images")

        # Build message with images
        content_blocks = []
        for page_num, image_bytes in enumerate(page_images, 1):
            # Encode as base64
            b64_image = base64.b64encode(image_bytes).decode("utf-8")
            content_blocks.append({
                "type": "image",
                "source": {
                    "type": "base64",
                    "media_type": "image/png",
                    "data": b64_image,
                },
            })
            content_blocks.append({
                "type": "text",
                "text": f"=== PAGE {page_num} ===",
            })

        # Add the extraction prompt
        content_blocks.append({
            "type": "text",
            "text": self._build_image_extraction_prompt(len(page_images)),
        })

        return self._call_anthropic_with_images(upload_id, filename, len(page_images), content_blocks)

    def _pdf_to_images(self, pdf_bytes: bytes) -> list[bytes]:
        """Convert PDF pages to PNG images."""
        try:
            import fitz  # pymupdf
        except ImportError:
            raise AnthropicExtractionError("PyMuPDF (fitz) not installed. Cannot render PDF pages as images.")

        images = []
        doc = fitz.open(stream=pdf_bytes, filetype="pdf")

        for page_num in range(len(doc)):
            page = doc[page_num]
            # Render at 2x for better OCR quality
            mat = fitz.Matrix(2, 2)
            pix = page.get_pixmap(matrix=mat, alpha=False)
            img_bytes = pix.tobytes("png")
            images.append(img_bytes)

        doc.close()
        return images

    def _build_extraction_prompt(self, document_text: str, page_count: int) -> str:
        """Build the extraction prompt for text-based input."""
        return f"""You are a medical document extraction specialist. Extract structured data from the following hospital discharge summary document to match the exact 3-page template from The Millennium Multispeciality Hospital & Diagnostic Center.

The document has {page_count} page(s). Source text with page markers:

{document_text}

Extract ALL fields matching the hospital's discharge summary template. Return ONLY valid JSON matching this exact schema:

{{
  "page1": {{
    "patient_details": {{
      "uhid": {{"value": "string or null", "status": "confirmed|uncertain|missing|conflicting", "evidence": [{{"source_page": int, "source_text": "string", "confidence": 0-100, "extraction_method": "text"}}], "warnings": []}},
      "ipd_number": {{...}},
      "patient_name": {{...}},
      "address": {{...}},
      "age": {{...}},
      "gender": {{...}},
      "treating_consultant": {{...}},
      "referring_doctor": {{...}},
      "tpa": {{...}},
      "insurance": {{...}},
      "admission_date": {{...}},
      "admission_time": {{...}},
      "discharge_date": {{...}},
      "discharge_time": {{...}}
    }},
    "clinical_summary": {{
      "chief_complaints": {{...}},
      "condition_at_discharge": {{...}},
      "diagnosis": {{...}},
      "investigation": {{...}},
      "treatment_given": [
        {{
          "serial_number": {{...}},
          "medicine": {{...}},
          "route": {{...}},
          "m_qty": {{...}},
          "a_qty": {{...}},
          "e_qty": {{...}},
          "n_qty": {{...}},
          "af_bf": {{...}},
          "duration": {{...}},
          "instructions": {{...}}
        }}
      ]
    }}
  }},
  "page2": {{
    "treatment_advised": [
      {{"serial_number": {{...}}, "medicine": {{...}}, "route": {{...}}, "m_qty": {{...}}, "a_qty": {{...}}, "e_qty": {{...}}, "n_qty": {{...}}, "af_bf": {{...}}, "duration": {{...}}, "instructions": {{...}}}}
    ],
    "follow_up_date": {{...}},
    "advice_on_follow_up": {{...}},
    "investigation_advised_on_fu": {{...}},
    "advice_at_discharge": {{...}},
    "discharge_summary_finalized_by": {{...}},
    "emergency_instructions": {{...}},
    "emergency_contact": {{...}},
    "hindi_instructions": {{...}}
  }},
  "page3": {{
    "patient_acknowledgement": {{...}},
    "discharge_card_received_by": {{...}},
    "medical_officer": {{...}},
    "treating_doctor": {{...}},
    "authorization_date": {{...}}
  }},
  "global_warnings": [],
  "global_conflicts": [],
  "missing_critical_fields": []
}}

CRITICAL RULES:
1. NEVER invent patient names, UHID, IPD numbers, diagnoses, medications, dosages, dates, or any clinical information
2. Only extract information EXPLICITLY present in the source text
3. If a field is not found, set status to "missing" and value to null
4. If multiple sources disagree, set status to "conflicting" and list all values in warnings
5. If uncertain (illegible, ambiguous), set status to "uncertain"
6. ALWAYS include evidence: source_page (page number), source_text (exact quote), confidence (0-100), extraction_method ("text")
7. For medication tables, preserve EACH row as a separate object - do not merge medications
8. Table columns: S.No, Medicine, Route, M-Qty, A-Qty, E-Qty, N-Qty, AF/BF, Duration, Instructions
9. The legend: M=Morning, A=Afternoon, E=Evening, N=Night, AF=After Food, BF=Before Food
10. Page 3 is mostly static template - only extract if patient-specific data appears there
"""

    def _build_image_extraction_prompt(self, page_count: int) -> str:
        """Build the extraction prompt for image-based input."""
        return f"""You are a medical document extraction specialist. The following images show a hospital discharge summary from The Millennium Multispeciality Hospital & Diagnostic Center (3-page template).

There are {page_count} page image(s) provided. Extract ALL fields matching the hospital's exact discharge summary template.

Return ONLY valid JSON matching this schema:

{{
  "page1": {{
    "patient_details": {{
      "uhid": {{"value": "string or null", "status": "confirmed|uncertain|missing|conflicting", "evidence": [{{"source_page": int, "source_text": "string", "confidence": 0-100, "extraction_method": "image"}}], "warnings": []}},
      "ipd_number": {{...}},
      "patient_name": {{...}},
      "address": {{...}},
      "age": {{...}},
      "gender": {{...}},
      "treating_consultant": {{...}},
      "referring_doctor": {{...}},
      "tpa": {{...}},
      "insurance": {{...}},
      "admission_date": {{...}},
      "admission_time": {{...}},
      "discharge_date": {{...}},
      "discharge_time": {{...}}
    }},
    "clinical_summary": {{
      "chief_complaints": {{...}},
      "condition_at_discharge": {{...}},
      "diagnosis": {{...}},
      "investigation": {{...}},
      "treatment_given": [
        {{
          "serial_number": {{...}},
          "medicine": {{...}},
          "route": {{...}},
          "m_qty": {{...}},
          "a_qty": {{...}},
          "e_qty": {{...}},
          "n_qty": {{...}},
          "af_bf": {{...}},
          "duration": {{...}},
          "instructions": {{...}}
        }}
      ]
    }}
  }},
  "page2": {{
    "treatment_advised": [
      {{"serial_number": {{...}}, "medicine": {{...}}, "route": {{...}}, "m_qty": {{...}}, "a_qty": {{...}}, "e_qty": {{...}}, "n_qty": {{...}}, "af_bf": {{...}}, "duration": {{...}}, "instructions": {{...}}}}
    ],
    "follow_up_date": {{...}},
    "advice_on_follow_up": {{...}},
    "investigation_advised_on_fu": {{...}},
    "advice_at_discharge": {{...}},
    "discharge_summary_finalized_by": {{...}},
    "emergency_instructions": {{...}},
    "emergency_contact": {{...}},
    "hindi_instructions": {{...}}
  }},
  "page3": {{
    "patient_acknowledgement": {{...}},
    "discharge_card_received_by": {{...}},
    "medical_officer": {{...}},
    "treating_doctor": {{...}},
    "authorization_date": {{...}}
  }},
  "global_warnings": [],
  "global_conflicts": [],
  "missing_critical_fields": []
}}

CRITICAL RULES:
1. NEVER invent patient names, UHID, IPD numbers, diagnoses, medications, dosages, dates, or any clinical information
2. Only extract information VISIBLY present in the document images
3. If a field is not found/readable, set status to "missing" and value to null
4. If uncertain (illegible, ambiguous handwriting), set status to "uncertain"
5. ALWAYS include evidence: source_page (page number), source_text (what you read), confidence (0-100), extraction_method ("image")
6. For medication tables, preserve EACH row as a separate object - do not merge medications
7. Table columns: S.No, Medicine, Route, M-Qty, A-Qty, E-Qty, N-Qty, AF/BF, Duration, Instructions
8. The legend: M=Morning, A=Afternoon, E=Evening, N=Night, AF=After Food, BF=Before Food
9. Page 3 is mostly static template - only extract if patient-specific data appears there
"""

    def _call_anthropic_and_parse(
        self,
        upload_id: UUID,
        filename: str,
        page_count: int,
        prompt: str,
        extraction_method: str,
    ) -> DischargeSummaryExtraction:
        """Call Anthropic API with text prompt and parse response."""
        last_error: Exception | None = None
        deadline = time.monotonic() + self._timeout

        for attempt in range(self._max_retries + 1):
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise AnthropicExtractionError(f"Extraction exceeded total time budget of {self._timeout}s") from last_error

            try:
                response = self._client.messages.create(
                    model=self._model,
                    max_tokens=8192,
                    temperature=0.1,
                    system="You are a medical document extraction specialist. Output ONLY valid JSON. No markdown, no explanations, no preamble.",
                    messages=[{"role": "user", "content": prompt}],
                    timeout=min(60, remaining),
                )

                # Extract text from response
                text_content = ""
                for block in response.content:
                    if block.type == "text":
                        text_content = block.text
                        break

                if not text_content:
                    raise AnthropicExtractionError("Anthropic returned no text content")

                return self._parse_extraction_response(
                    upload_id, filename, page_count, text_content, extraction_method
                )

            except RateLimitError as exc:
                last_error = AnthropicExtractionError(f"Rate limited: {exc}")
                if attempt < self._max_retries:
                    time.sleep(min(2 ** attempt, remaining))
                    continue
                raise
            except APITimeoutError as exc:
                last_error = AnthropicExtractionError(f"Request timed out: {exc}")
                if attempt < self._max_retries:
                    time.sleep(min(2 ** attempt, remaining))
                    continue
                raise
            except APIError as exc:
                last_error = AnthropicExtractionError(f"Anthropic API error: {exc}")
                if attempt < self._max_retries:
                    time.sleep(min(2 ** attempt, remaining))
                    continue
                raise
            except Exception as exc:
                last_error = AnthropicExtractionError(f"Unexpected error: {exc}")
                if attempt < self._max_retries:
                    time.sleep(min(2 ** attempt, remaining))
                    continue
                raise

        raise last_error or AnthropicExtractionError("Extraction failed after all retries")

    def _call_anthropic_with_images(
        self,
        upload_id: UUID,
        filename: str,
        page_count: int,
        content_blocks: list[dict],
    ) -> DischargeSummaryExtraction:
        """Call Anthropic API with images and parse response."""
        last_error: Exception | None = None
        deadline = time.monotonic() + self._timeout

        for attempt in range(self._max_retries + 1):
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise AnthropicExtractionError(f"Extraction exceeded total time budget of {self._timeout}s") from last_error

            try:
                response = self._client.messages.create(
                    model=self._model,
                    max_tokens=8192,
                    temperature=0.1,
                    system="You are a medical document extraction specialist. Output ONLY valid JSON. No markdown, no explanations, no preamble.",
                    messages=[{"role": "user", "content": content_blocks}],
                    timeout=min(60, remaining),
                )

                text_content = ""
                for block in response.content:
                    if block.type == "text":
                        text_content = block.text
                        break

                if not text_content:
                    raise AnthropicExtractionError("Anthropic returned no text content")

                return self._parse_extraction_response(
                    upload_id, filename, page_count, text_content, "image"
                )

            except RateLimitError as exc:
                last_error = AnthropicExtractionError(f"Rate limited: {exc}")
                if attempt < self._max_retries:
                    time.sleep(min(2 ** attempt, remaining))
                    continue
                raise
            except APITimeoutError as exc:
                last_error = AnthropicExtractionError(f"Request timed out: {exc}")
                if attempt < self._max_retries:
                    time.sleep(min(2 ** attempt, remaining))
                    continue
                raise
            except APIError as exc:
                last_error = AnthropicExtractionError(f"Anthropic API error: {exc}")
                if attempt < self._max_retries:
                    time.sleep(min(2 ** attempt, remaining))
                    continue
                raise
            except Exception as exc:
                last_error = AnthropicExtractionError(f"Unexpected error: {exc}")
                if attempt < self._max_retries:
                    time.sleep(min(2 ** attempt, remaining))
                    continue
                raise

        raise last_error or AnthropicExtractionError("Extraction failed after all retries")

    def _parse_extraction_response(
        self,
        upload_id: UUID,
        filename: str,
        page_count: int,
        response_text: str,
        extraction_method: str,
    ) -> DischargeSummaryExtraction:
        """Parse and validate the JSON response from Anthropic."""
        # Strip markdown fences if present
        cleaned = response_text.strip()
        if cleaned.startswith("```json"):
            cleaned = cleaned[7:]
        if cleaned.startswith("```"):
            cleaned = cleaned[3:]
        if cleaned.endswith("```"):
            cleaned = cleaned[:-3]
        cleaned = cleaned.strip()

        # Find JSON object
        start = cleaned.find("{")
        if start == -1:
            raise AnthropicExtractionError("No JSON object found in response")

        # Find matching closing brace
        depth = 0
        end = -1
        for i in range(start, len(cleaned)):
            if cleaned[i] == "{":
                depth += 1
            elif cleaned[i] == "}":
                depth -= 1
                if depth == 0:
                    end = i + 1
                    break

        if end == -1:
            raise AnthropicExtractionError("Unbalanced JSON in response")

        json_text = cleaned[start:end]

        try:
            data = json.loads(json_text)
        except json.JSONDecodeError as exc:
            raise AnthropicExtractionError(f"Invalid JSON in response: {exc}") from exc

        # Validate and construct the extraction object
        return self._construct_extraction(upload_id, filename, page_count, data, extraction_method)

    def _construct_extraction(
        self,
        upload_id: UUID,
        filename: str,
        page_count: int,
        data: dict[str, Any],
        extraction_method: str,
    ) -> DischargeSummaryExtraction:
        """Construct DischargeSummaryExtraction from parsed JSON data."""

        def parse_field(field_data: dict | None, page: int = 1) -> ExtractedField:
            if not field_data:
                return ExtractedField(status="missing")
            evidence = []
            for ev in field_data.get("evidence", []):
                evidence.append(Evidence(
                    source_page=ev.get("source_page", page),
                    source_text=ev.get("source_text", ""),
                    confidence=ev.get("confidence", 50),
                    extraction_method=ev.get("extraction_method", extraction_method),
                ))
            return ExtractedField(
                value=field_data.get("value"),
                status=field_data.get("status", "missing"),
                evidence=evidence,
                warnings=field_data.get("warnings", []),
            )

        def parse_med_row(row_data: dict, page: int = 1) -> MedicationRow:
            return MedicationRow(
                serial_number=parse_field(row_data.get("serial_number"), page),
                medicine=parse_field(row_data.get("medicine"), page),
                route=parse_field(row_data.get("route"), page),
                m_qty=parse_field(row_data.get("m_qty"), page),
                a_qty=parse_field(row_data.get("a_qty"), page),
                e_qty=parse_field(row_data.get("e_qty"), page),
                n_qty=parse_field(row_data.get("n_qty"), page),
                af_bf=parse_field(row_data.get("af_bf"), page),
                duration=parse_field(row_data.get("duration"), page),
                instructions=parse_field(row_data.get("instructions"), page),
            )

        # Page 1
        p1 = data.get("page1", {})
        pd = p1.get("patient_details", {})
        cs = p1.get("clinical_summary", {})

        patient_details = PatientDetails(
            uhid=parse_field(pd.get("uhid"), 1),
            ipd_number=parse_field(pd.get("ipd_number"), 1),
            patient_name=parse_field(pd.get("patient_name"), 1),
            address=parse_field(pd.get("address"), 1),
            age=parse_field(pd.get("age"), 1),
            gender=parse_field(pd.get("gender"), 1),
            treating_consultant=parse_field(pd.get("treating_consultant"), 1),
            referring_doctor=parse_field(pd.get("referring_doctor"), 1),
            tpa=parse_field(pd.get("tpa"), 1),
            insurance=parse_field(pd.get("insurance"), 1),
            admission_date=parse_field(pd.get("admission_date"), 1),
            admission_time=parse_field(pd.get("admission_time"), 1),
            discharge_date=parse_field(pd.get("discharge_date"), 1),
            discharge_time=parse_field(pd.get("discharge_time"), 1),
        )

        treatment_given = [parse_med_row(r, 1) for r in cs.get("treatment_given", [])]

        clinical_summary = ClinicalSummary(
            chief_complaints=parse_field(cs.get("chief_complaints"), 1),
            condition_at_discharge=parse_field(cs.get("condition_at_discharge"), 1),
            diagnosis=parse_field(cs.get("diagnosis"), 1),
            investigation=parse_field(cs.get("investigation"), 1),
            treatment_given=treatment_given,
        )

        page1 = Page1Data(patient_details=patient_details, clinical_summary=clinical_summary)

        # Page 2
        p2 = data.get("page2", {})
        page2 = Page2Data(
            treatment_advised=[parse_med_row(r, 2) for r in p2.get("treatment_advised", [])],
            follow_up_date=parse_field(p2.get("follow_up_date"), 2),
            advice_on_follow_up=parse_field(p2.get("advice_on_follow_up"), 2),
            investigation_advised_on_fu=parse_field(p2.get("investigation_advised_on_fu"), 2),
            advice_at_discharge=parse_field(p2.get("advice_at_discharge"), 2),
            discharge_summary_finalized_by=parse_field(p2.get("discharge_summary_finalized_by"), 2),
            emergency_instructions=parse_field(p2.get("emergency_instructions"), 2),
            emergency_contact=parse_field(p2.get("emergency_contact"), 2),
            hindi_instructions=parse_field(p2.get("hindi_instructions"), 2),
        )

        # Page 3
        p3 = data.get("page3", {})
        page3 = Page3Data(
            patient_acknowledgement=parse_field(p3.get("patient_acknowledgement"), 3),
            discharge_card_received_by=parse_field(p3.get("discharge_card_received_by"), 3),
            medical_officer=parse_field(p3.get("medical_officer"), 3),
            treating_doctor=parse_field(p3.get("treating_doctor"), 3),
            authorization_date=parse_field(p3.get("authorization_date"), 3),
        )

        extraction = DischargeSummaryExtraction(
            source_document_pages=page_count,
            extraction_model=self._model,
            page1=page1,
            page2=page2,
            page3=page3,
            global_warnings=data.get("global_warnings", []),
            global_conflicts=data.get("global_conflicts", []),
            missing_critical_fields=data.get("missing_critical_fields", []),
        )

        # Run validation
        validation_warnings = extraction.validate_completeness()
        extraction.global_warnings.extend(validation_warnings)

        return extraction

    def _empty_extraction(
        self,
        upload_id: UUID,
        filename: str,
        page_count: int,
        reason: str,
    ) -> DischargeSummaryExtraction:
        """Create an empty extraction with a warning."""
        return DischargeSummaryExtraction(
            source_document_pages=page_count,
            extraction_model=self._model,
            page1=Page1Data(),
            page2=Page2Data(),
            page3=Page3Data(),
            global_warnings=[reason],
            missing_critical_fields=["All fields - extraction failed"],
        )

    def close(self) -> None:
        """Close the HTTP client."""
        self._client.close()


def create_anthropic_extractor(
    ocr_service: OcrServiceInterface | None = None,
) -> AnthropicExtractor:
    """Factory function to create an AnthropicExtractor with settings."""
    return AnthropicExtractor(
        ocr_service=ocr_service,
    )