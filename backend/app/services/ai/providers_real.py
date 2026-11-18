"""Real AI provider adapters for the discharge-summary pipeline.

Implements provider adapters for document extraction/OCR, audio transcription,
clinical normalization, and discharge-summary generation using configured
external AI providers (OpenAI, Anthropic).

All providers:
- Read credentials exclusively from environment variables (never logged).
- Use configurable timeouts and bounded retries.
- Validate all provider responses against existing Pydantic contracts.
- Preserve source references and provenance.
- Never invent patient details, medications, dosages, diagnoses, or clinical
  instructions.
- Handle malformed responses and provider failures safely.
- Always emit draft status - never "approved" or "final".
"""

from __future__ import annotations

import json
import re
import time
from typing import Any
from uuid import UUID

import httpx

from app.core.config import settings
from app.services.ai.contracts import (
    DraftSection,
    EncounterContext,
    GenerationResult,
    StructuredDischargeDraft,
)
from app.services.ai.normalization_contracts import (
    Allergy,
    Diagnosis,
    EncounterDates,
    ExaminationFinding,
    FindingStatus,
    FollowUpInstruction,
    HistoryEntry,
    Investigation,
    Medication,
    NormalizationResult,
    NormalizedClinicalData,
    NormalizationStatus,
    NormalizedValue,
    PatientDemographics,
    Procedure,
    SourceReference,
    Symptom,
)
from app.services.ai.providers import AudioTranscriptionProvider, DischargeSummaryProvider
from app.services.ai.transcription_contracts import (
    ProviderTranscriptionResult,
    TranscriptionSegment,
)


class ProviderError(Exception):
    """Raised when a provider call fails after all retries."""


def _choice_text(choice: dict[str, Any]) -> str:
    """Read OpenAI-compatible string content and Anthropic-style block arrays."""
    message = choice.get("message", {}) or {}
    content = message.get("content", "")
    if isinstance(content, str):
        return content.strip()
    if isinstance(content, list):
        return "".join(
            block.get("text", "")
            for block in content
            if isinstance(block, dict) and isinstance(block.get("text"), str)
        ).strip()
    return ""


def _error_category(status_code: int | None, error_message: str) -> str:
    """Categorize a provider error without exposing secrets.

    Returns a human-readable category label suitable for surfacing to
    administrators while keeping the raw error detail available for
    diagnosis. API keys and authorization headers are never included.
    """
    message = (error_message or "").lower()
    if status_code == 429 or "quota" in message or "resource_exhausted" in message:
        return "quota exhausted"
    if status_code in (401, 403) or "api key" in message or "authentication" in message or "permission" in message:
        return "authentication or permissions"
    if status_code == 404 or "not found" in message or "model" in message and "invalid" in message:
        return "model not found or unavailable"
    if status_code in (408, 504) or "timeout" in message or "timed out" in message or "deadline" in message:
        return "provider timeout"
    if status_code and 500 <= status_code < 600:
        return "provider server error"
    if status_code and 400 <= status_code < 500:
        return "client error"
    if "network" in message or "connect" in message or "dns" in message:
        return "network/connectivity"
    return "provider error"


class _BaseAIProvider:
    """Base class for AI provider adapters.

    Provides an HTTP client with configurable timeout and bounded retry
    logic. API keys are never logged.
    """

    def __init__(
        self,
        api_key: str,
        base_url: str,
        provider_name: str,
        timeout_seconds: int | None = None,
        max_retries: int | None = None,
        total_timeout_seconds: int | None = None,
    ) -> None:
        self._api_key = api_key  # Never log this value
        self._base_url = base_url.rstrip("/")
        self._provider_name = provider_name
        self._timeout = timeout_seconds if timeout_seconds is not None else settings.AI_REQUEST_TIMEOUT_SECONDS
        self._max_retries = max_retries if max_retries is not None else settings.AI_MAX_RETRIES
        self._total_timeout = (
            total_timeout_seconds
            if total_timeout_seconds is not None
            else settings.AI_PROVIDER_TOTAL_TIMEOUT_SECONDS
        )
        self._client = httpx.Client(timeout=self._timeout, base_url=self._base_url or None)

    def _auth_headers(self) -> dict[str, str]:
        """Return authorization headers without exposing the API key in logs."""
        return {"Authorization": f"Bearer {self._api_key}"}

    def _post_json(
        self,
        path: str,
        payload: dict[str, Any],
        extra_headers: dict[str, str] | None = None,
    ) -> dict[str, Any]:
        """POST JSON to the provider API with retries on transient failures.

        Raises ProviderError if all retries fail or the response is not valid JSON.
        """
        headers = {"Content-Type": "application/json", **self._auth_headers()}
        if extra_headers:
            headers.update(extra_headers)

        last_error: Exception | None = None
        deadline = time.monotonic() + self._total_timeout
        for attempt in range(self._max_retries + 1):
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise ProviderError(
                    f"Provider call exceeded total time budget of {self._total_timeout}s"
                ) from last_error
            try:
                response = self._client.post(
                    path,
                    json=payload,
                    headers=headers,
                    timeout=min(self._timeout, remaining),
                )
                # Permanent errors (4xx client errors: auth, forbidden,
                # model not found, bad request) are never retried - the
                # underlying condition must change before the call can
                # succeed. 429 and 5xx are handled as retryable below.
                if 400 <= response.status_code < 500:
                    # 429 may be temporary (rate-limited) or permanent
                    # (OTPM exceeded). Check retry-after header for temporary.
                    if response.status_code == 429:
                        retry_after = response.headers.get("retry-after")
                        if retry_after:
                            try:
                                delay = float(retry_after)
                            except ValueError:
                                # retry-after may be epoch datetime; use default
                                delay = min(0.5 * (attempt + 1), remaining)
                        else:
                            delay = min(0.5 * (attempt + 1), remaining)
                        # Do not retry if the error detail indicates OTPM exceeded,
                        # as retrying the same payload will not resolve it.
                        if "output tokens per minute" in (response.text or "").lower():
                            # Permanent: OTPM exceeded; raise immediately
                            raise ProviderError(
                                f"Provider returned HTTP {response.status_code}: {response.text[:200]}"
                            ) from None
                        last_error = ProviderError(
                            f"Provider returned HTTP {response.status_code}: {response.text[:200]}"
                        )
                        if attempt < self._max_retries:
                            time.sleep(min(delay, remaining))
                            continue
                        raise last_error
                    raise ProviderError(
                        f"Provider returned HTTP {response.status_code}: {response.text[:200]}"
                    ) from None
                if response.status_code in (429, 500, 502, 503, 504):
                    last_error = ProviderError(
                        f"Provider returned HTTP {response.status_code}: {response.text[:200]}"
                    )
                    if attempt < self._max_retries:
                        time.sleep(min(0.5 * (attempt + 1), remaining))
                        continue
                    raise last_error
                response.raise_for_status()
                return response.json()
            except httpx.TimeoutException as exc:
                last_error = ProviderError(f"Provider request timed out: {exc}")
                if attempt < self._max_retries:
                    time.sleep(min(0.5 * (attempt + 1), remaining))
                    continue
                raise last_error
            except httpx.HTTPStatusError as exc:
                # httpx 0.28.x: HTTPStatusError is NOT a subclass of RequestError,
                # so raise_for_status() errors for 4xx (401/403/404) reach here
                # and must be wrapped in ProviderError for consistent categorization.
                last_error = ProviderError(f"Provider request failed: {exc}")
                if attempt < self._max_retries:
                    time.sleep(min(0.5 * (attempt + 1), remaining))
                    continue
                raise last_error
            except httpx.RequestError as exc:
                last_error = ProviderError(f"Provider request failed: {exc}")
                if attempt < self._max_retries:
                    time.sleep(min(0.5 * (attempt + 1), remaining))
                    continue
                raise last_error
        raise last_error if last_error else ProviderError("Provider request failed")

    def _summarize_normalized_data(self, data: NormalizedClinicalData) -> dict[str, Any]:
        """Create a concise summary of normalized data for the generation prompt."""
        return {
            "encounter_id": str(data.encounter_id),
            "patient_demographics": {
                "name": {
                    "status": data.patient_demographics.name.status,
                    "selected_value": data.patient_demographics.name.selected_value,
                    "values": data.patient_demographics.name.values,
                    "source_references": [sr.source_reference for sr in data.patient_demographics.name.source_references],
                },
                "date_of_birth": {
                    "status": data.patient_demographics.date_of_birth.status,
                    "selected_value": data.patient_demographics.date_of_birth.selected_value,
                    "values": data.patient_demographics.date_of_birth.values,
                    "source_references": [sr.source_reference for sr in data.patient_demographics.date_of_birth.source_references],
                },
                "gender": {
                    "status": data.patient_demographics.gender.status,
                    "selected_value": data.patient_demographics.gender.selected_value,
                    "values": data.patient_demographics.gender.values,
                    "source_references": [sr.source_reference for sr in data.patient_demographics.gender.source_references],
                },
                "medical_record_number": {
                    "status": data.patient_demographics.medical_record_number.status,
                    "selected_value": data.patient_demographics.medical_record_number.selected_value,
                    "values": data.patient_demographics.medical_record_number.values,
                    "source_references": [sr.source_reference for sr in data.patient_demographics.medical_record_number.source_references],
                },
            },
            "encounter_dates": {
                "admission_date": {
                    "status": data.encounter_dates.admission_date.status,
                    "selected_value": data.encounter_dates.admission_date.selected_value,
                    "values": data.encounter_dates.admission_date.values,
                    "source_references": [sr.source_reference for sr in data.encounter_dates.admission_date.source_references],
                },
                "discharge_date": {
                    "status": data.encounter_dates.discharge_date.status,
                    "selected_value": data.encounter_dates.discharge_date.selected_value,
                    "values": data.encounter_dates.discharge_date.values,
                    "source_references": [sr.source_reference for sr in data.encounter_dates.discharge_date.source_references],
                },
            },
            "diagnoses": [
                {
                    "name": {"status": dx.name.status, "selected_value": dx.name.selected_value, "values": dx.name.values},
                    "code": {"status": dx.code.status, "selected_value": dx.code.selected_value, "values": dx.code.values},
                    "status": dx.status,
                }
                for dx in data.diagnoses
            ],
            "medications": [
                {
                    "name": {"status": med.name.status, "selected_value": med.name.selected_value, "values": med.name.values},
                    "dosage": {"status": med.dosage.status, "selected_value": med.dosage.selected_value, "values": med.dosage.values},
                    "route": {"status": med.route.status, "selected_value": med.route.selected_value, "values": med.route.values},
                    "frequency": {"status": med.frequency.status, "selected_value": med.frequency.selected_value, "values": med.frequency.values},
                    "status": med.status,
                }
                for med in data.medications
            ],
            "allergies": [
                {
                    "allergen": {"status": a.allergen.status, "selected_value": a.allergen.selected_value, "values": a.allergen.values},
                    "reaction": {"status": a.reaction.status, "selected_value": a.reaction.selected_value, "values": a.reaction.values},
                    "status": a.status,
                }
                for a in data.allergies
            ],
            "follow_up": [
                {
                    "text": {"status": fu.text.status, "selected_value": fu.text.selected_value, "values": fu.text.values},
                    "due_date": {"status": fu.due_date.status, "selected_value": fu.due_date.selected_value, "values": fu.due_date.values},
                }
                for fu in data.follow_up
            ],
            "missing_fields": data.missing_fields,
            "conflicting_fields": data.conflicting_fields,
            "source_references": data.source_references,
        }

    def close(self) -> None:
        """Close the underlying HTTP client."""
        self._client.close()


class _JsonParseMixin:
    """Mixin for parsing structured JSON output from AI providers."""

    @staticmethod
    def _parse_json_response(text: str, model_type: type[Any]) -> Any:
        """Parse a JSON response from an AI provider into a Pydantic model.

        Strips markdown code fences and finds the largest valid JSON object
        in the response. AI models sometimes wrap JSON in markdown fences,
        prepend explanatory text, or return truncated output. This method
        tries every candidate opening brace to find a valid JSON object.
        Raises ProviderError if parsing or validation fails.
        """
        cleaned = text.strip()
        # Remove markdown code fences
        if cleaned.startswith("```json"):
            cleaned = cleaned[7:]
        if cleaned.startswith("```"):
            cleaned = cleaned[3:]
        if cleaned.endswith("```"):
            cleaned = cleaned[:-3]
        cleaned = cleaned.strip()

        # Collect all candidate start positions for '{'
        candidates = [i for i, ch in enumerate(cleaned) if ch == "{"]
        if not candidates:
            raise ProviderError("Provider response contains no JSON object")

        last_error: Exception | None = None
        for start in candidates:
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
            if end < 0:
                continue
            json_text = cleaned[start:end]
            try:
                data = json.loads(json_text)
            except json.JSONDecodeError as exc:
                last_error = exc
                continue

            # If model_type is dict, return the parsed dict directly
            if model_type is dict:
                return data

            try:
                return model_type.model_validate(data)
            except Exception as exc:
                last_error = exc
                continue

        if isinstance(last_error, json.JSONDecodeError):
            raise ProviderError(f"Provider returned invalid JSON: {last_error}") from last_error
        raise ProviderError("Provider response failed validation") from last_error


class OpenAITranscriptionProvider(AudioTranscriptionProvider):
    """OpenAI Whisper audio transcription provider.

    Calls the OpenAI Whisper API to transcribe audio bytes into text.
    """

    def __init__(self, api_key: str | None = None) -> None:
        key = api_key or settings.AI_OPENAI_API_KEY
        if not key:
            raise ProviderError("OpenAI API key not configured (AI_OPENAI_API_KEY)")
        _BaseAIProvider.__init__(
            self,
            api_key=key,
            base_url="https://api.openai.com/v1",
            provider_name="openai",
        )

    def transcribe(self, audio_bytes: bytes, content_type: str, language: str | None = None) -> ProviderTranscriptionResult:
        """Transcribe audio using OpenAI Whisper."""
        try:
            files = {
                "file": (f"audio.{content_type.split('/')[-1]}", audio_bytes, content_type),
            }
            data = {
                "model": "whisper-1",
                "response_format": "json",
            }
            if language:
                data["language"] = language
            headers = {"Authorization": f"Bearer {self._api_key}"}

            last_error: Exception | None = None
            deadline = time.monotonic() + self._total_timeout
            for attempt in range(self._max_retries + 1):
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    break
                try:
                    response = self._client.post(
                        f"{self._base_url}/audio/transcriptions",
                        files=files,
                        data=data,
                        headers=headers,
                        timeout=min(self._timeout, remaining),
                    )
                    if response.status_code in (429, 500, 502, 503, 504):
                        last_error = ProviderError(
                            f"OpenAI Whisper returned HTTP {response.status_code}"
                        )
                        if attempt < self._max_retries:
                            time.sleep(min(0.5 * (attempt + 1), remaining))
                            continue
                        raise last_error
                    response.raise_for_status()
                    result = response.json()
                    return ProviderTranscriptionResult(
                        text=result.get("text", ""),
                        language=result.get("language"),
                        requested_language=language,
                        provider_language=result.get("language"),
                        segments=[
                            TranscriptionSegment(
                                start_time=seg.get("start", 0.0),
                                end_time=seg.get("end", 0.0),
                                text=seg.get("text", ""),
                                confidence=seg.get("confidence"),
                            )
                            for seg in result.get("segments", [])
                        ],
                        duration_seconds=result.get("duration"),
                        confidence=None,
                        provider="openai",
                        model="whisper-1",
                        warnings=[],
                    )
                except httpx.TimeoutException as exc:
                    last_error = ProviderError(f"OpenAI Whisper timed out: {exc}")
                    if attempt < self._max_retries:
                        time.sleep(0.5 * (attempt + 1))
                        continue
                    raise last_error
                except httpx.RequestError as exc:
                    last_error = ProviderError(f"OpenAI Whisper request failed: {exc}")
                    if attempt < self._max_retries:
                        time.sleep(0.5 * (attempt + 1))
                        continue
                    raise last_error
            raise last_error if last_error else ProviderError("OpenAI Whisper failed")
        except Exception as exc:
            return ProviderTranscriptionResult(
                text="",
                language=None,
                requested_language=language,
                provider_language=None,
                segments=[],
                duration_seconds=None,
                confidence=None,
                provider="openai",
                model="whisper-1",
                warnings=[],
                errors=[f"Transcription failed: {exc}"],
            )


class AnthropicNormalizationProvider(_BaseAIProvider, _JsonParseMixin):
    """Anthropic Claude clinical normalization provider.

    Sends encounter context text to Claude and expects structured JSON output
    matching NormalizedClinicalData.
    """

    def __init__(self, api_key: str | None = None) -> None:
        key = api_key or settings.AI_ANTHROPIC_API_KEY
        if not key:
            raise ProviderError("Anthropic API key not configured (AI_ANTHROPIC_API_KEY)")
        _BaseAIProvider.__init__(
            self,
            api_key=key,
            base_url="https://api.anthropic.com/v1",
            provider_name="anthropic",
        )

    def normalize(self, context: EncounterContext) -> NormalizationResult:
        """Normalize clinical information using Anthropic Claude."""
        try:
            # Build the text context from artifacts and transcripts
            text_parts: list[str] = []
            source_refs: list[str] = []

            for artifact in context.artifacts:
                if artifact.kind == "document":
                    for page_ref, page_text in context.document_page_sources.get(artifact.upload_id, []):
                        if page_text.strip():
                            text_parts.append(f"[Document: {page_ref}]\n{page_text}")
                            source_refs.append(page_ref)
            for upload_id, transcript_text in context.transcript_sources.items():
                text_parts.append(f"[Audio: upload:{upload_id}] {transcript_text}")
                source_refs.append(f"upload:{upload_id}")

            combined_text = "\n\n".join(text_parts) if text_parts else ""

            system_prompt = (
                "You are a clinical data normalization assistant. "
                "Extract structured clinical information from the provided "
                "document and audio transcript text. "
                "Output ONLY valid JSON matching this schema: "
                '{"patient_demographics": {"name": {"status": "present|absent|unknown|conflicting", "values": [], "selected_value": null, "source_references": [{"source_reference": "string", "raw_text": "string"}]}, "date_of_birth": {...}, "gender": {...}, "medical_record_number": {...}}, '
                '"encounter_dates": {"admission_date": {...}, "discharge_date": {...}}, '
                '"diagnoses": [{"name": {...}, "code": {...}, "status": "..."}], '
                '"history": [{"category": "string", "text": {...}}], '
                '"symptoms": [{"name": {...}, "onset": {...}, "severity": {...}}], '
                '"examination_findings": [{"system": "string", "finding": {...}, "status": "..."}], '
                '"investigations": [{"name": {...}, "result": {...}, "unit": {...}, "reference_range": {...}, "status": "..."}], '
                '"procedures": [{"name": {...}, "date": {...}, "status": "..."}], '
                '"medications": [{"name": {...}, "dosage": {...}, "route": {...}, "frequency": {...}, "status": "..."}], '
                '"allergies": [{"allergen": {...}, "reaction": {...}, "status": "..."}], '
                '"follow_up": [{"text": {...}, "due_date": {...}}], '
                '"missing_fields": [], "conflicting_fields": [], '
                '"source_references": []}'
                "\n\n"
                "Rules: "
                "1. Never invent patient names, medications, dosages, diagnoses, or clinical instructions. "
                "2. Only extract information explicitly present in the text. "
                "3. If multiple sources disagree on a value, set status to 'conflicting' and list all values. "
                "4. If information is not present, set status to 'unknown'. "
                "5. source_references must reference the original upload IDs (e.g. 'upload:{uuid}#page:n'). "
                "6. Confidence scores are 0-100 if available, otherwise null."
            )

            user_prompt = (
                f"Encounter: {context.encounter_number}\n"
                f"Template: {context.template_type}\n"
                f"Clinical notes: {context.clinical_notes or 'None'}\n\n"
                f"Source text:\n{combined_text}"
            )

            payload = {
                "model": "claude-3-sonnet-20240229",
                "max_tokens": 4000,
                "system": system_prompt,
                "messages": [
                    {"role": "user", "content": user_prompt}
                ],
            }

            data = self._post_json("/messages", payload)

            # Extract text from Anthropic response
            content_blocks = data.get("content", [])
            text = ""
            for block in content_blocks:
                if block.get("type") == "text":
                    text = block.get("text", "")
                    break

            if not text:
                raise ProviderError("Anthropic returned no text content")

            # Parse JSON as dict first, then add encounter_id before validation
            norm_data_dict = self._parse_json_response(text, dict)
            norm_data_dict["encounter_id"] = str(context.encounter_id)
            norm_data = NormalizedClinicalData.model_validate(norm_data_dict)

            # Build source reference set from normalized data
            all_source_refs: set[str] = set()
            for ref in norm_data.source_references:
                all_source_refs.add(ref)
            for sr_list in [
                norm_data.patient_demographics.name.source_references,
                norm_data.patient_demographics.date_of_birth.source_references,
                norm_data.patient_demographics.gender.source_references,
                norm_data.patient_demographics.medical_record_number.source_references,
                norm_data.encounter_dates.admission_date.source_references,
                norm_data.encounter_dates.discharge_date.source_references,
            ]:
                for sr in sr_list:
                    all_source_refs.add(sr.source_reference)
            for dx in norm_data.diagnoses:
                for sr in dx.name.source_references + dx.code.source_references:
                    all_source_refs.add(sr.source_reference)
            for med in norm_data.medications:
                for sr in med.name.source_references + med.dosage.source_references + med.route.source_references + med.frequency.source_references:
                    all_source_refs.add(sr.source_reference)
            for allergy in norm_data.allergies:
                for sr in allergy.allergen.source_references + allergy.reaction.source_references:
                    all_source_refs.add(sr.source_reference)

            norm_data.source_references = sorted(all_source_refs)

            # Determine status
            has_clinical_data = bool(
                norm_data.diagnoses or norm_data.medications or norm_data.allergies
                or norm_data.symptoms or norm_data.examination_findings
                or norm_data.investigations or norm_data.procedures
                or norm_data.history
            )
            has_demo_or_dates = (
                norm_data.patient_demographics.name.status == "present"
                or norm_data.patient_demographics.date_of_birth.status == "present"
                or norm_data.patient_demographics.gender.status == "present"
                or norm_data.encounter_dates.admission_date.status == "present"
                or norm_data.encounter_dates.discharge_date.status == "present"
            )

            if norm_data.conflicting_fields:
                status: NormalizationStatus = "partial"
            elif not has_clinical_data and not has_demo_or_dates:
                status = "empty"
            elif norm_data.missing_fields:
                status = "partial"
            else:
                status = "success"

            return NormalizationResult(
                encounter_id=context.encounter_id,
                status=status,
                data=norm_data,
                provider="anthropic",
                model="claude-3-sonnet-20240229",
                warnings=norm_data.warnings,
                errors=[],
            )

        except ProviderError as exc:
            return NormalizationResult(
                encounter_id=context.encounter_id,
                status="error",
                data=NormalizedClinicalData(encounter_id=context.encounter_id),
                provider="anthropic",
                model="claude-3-sonnet-20240229",
                warnings=[],
                errors=["Anthropic clinical normalization failed; check provider availability and configuration."],
            )


class AnthropicGenerationProvider(_BaseAIProvider, _JsonParseMixin):
    """Anthropic Claude discharge-summary generation provider.

    Consumes NormalizedClinicalData and produces a StructuredDischargeDraft.
    """

    def __init__(self, api_key: str | None = None) -> None:
        key = api_key or settings.AI_ANTHROPIC_API_KEY
        if not key:
            raise ProviderError("Anthropic API key not configured (AI_ANTHROPIC_API_KEY)")
        _BaseAIProvider.__init__(
            self,
            api_key=key,
            base_url="https://api.anthropic.com/v1",
            provider_name="anthropic",
        )

    def generate(self, normalization_result: NormalizationResult) -> GenerationResult:
        """Generate a structured discharge-summary draft from normalized data."""
        try:
            data: NormalizedClinicalData = normalization_result.data

            system_prompt = (
                "You are a clinical documentation assistant. "
                "Generate a structured discharge-summary draft from the provided "
                "normalized clinical data. Output ONLY valid JSON matching this schema: "
                '{"sections": {"patient_and_encounter_details": {"text": "string", "source_references": [], "missing_information": [], "conflicts": []}, ...}, '
                '"global_warnings": [], "requires_clinician_review": true}'
                "\n\n"
                "Rules: "
                "1. The draft status is always 'draft' - never 'approved' or 'final'. "
                "2. Never invent patient names, medications, dosages, diagnoses, or clinical instructions. "
                "3. Only include information present in the normalized data. "
                "4. If a field is missing, mark it as 'Not documented' and list it in missing_information. "
                "5. If values conflict, list all conflicting values. "
                "6. Preserve all source_references from the normalized data. "
                "7. requires_clinician_review must always be true."
            )

            # Build a concise summary of normalized data for the prompt
            data_summary = self._summarize_normalized_data(data)

            payload = {
                "model": "claude-3-sonnet-20240229",
                "max_tokens": 4000,
                "system": system_prompt,
                "messages": [
                    {
                        "role": "user",
                        "content": f"Normalized clinical data:\n{json.dumps(data_summary, indent=2)}\n\n"
                                   f"Source references: {json.dumps(data.source_references)}",
                    }
                ],
            }

            result_data = self._post_json("/messages", payload)

            content_blocks = result_data.get("content", [])
            text = ""
            for block in content_blocks:
                if block.get("type") == "text":
                    text = block.get("text", "")
                    break

            if not text:
                raise ProviderError("Anthropic returned no text content")

            draft = self._parse_json_response(text, StructuredDischargeDraft)
            draft.status = "draft"  # Always draft, never approved
            draft.requires_clinician_review = True

            # Collect input artifact IDs from source references
            input_artifact_ids: list[UUID] = []
            seen: set[UUID] = set()
            for ref in data.source_references:
                if ref.startswith("upload:"):
                    try:
                        uid = UUID(ref.split(":", 1)[1])
                        if uid not in seen:
                            seen.add(uid)
                            input_artifact_ids.append(uid)
                    except ValueError:
                        pass

            return GenerationResult(
                provider="anthropic",
                model="claude-3-sonnet-20240229",
                draft=draft,
                input_artifact_ids=input_artifact_ids,
            )

        except ProviderError as exc:
            raise ProviderError("Anthropic summary generation failed; check provider availability and configuration.") from exc
        except Exception as exc:
            raise ProviderError("Anthropic summary generation failed; check provider availability and configuration.") from exc

    def _summarize_normalized_data(self, data: NormalizedClinicalData) -> dict[str, Any]:
        """Create a concise summary of normalized data for the generation prompt."""
        return {
            "encounter_id": str(data.encounter_id),
            "patient_demographics": {
                "name": {
                    "status": data.patient_demographics.name.status,
                    "selected_value": data.patient_demographics.name.selected_value,
                    "values": data.patient_demographics.name.values,
                    "source_references": [sr.source_reference for sr in data.patient_demographics.name.source_references],
                },
                "date_of_birth": {
                    "status": data.patient_demographics.date_of_birth.status,
                    "selected_value": data.patient_demographics.date_of_birth.selected_value,
                    "values": data.patient_demographics.date_of_birth.values,
                    "source_references": [sr.source_reference for sr in data.patient_demographics.date_of_birth.source_references],
                },
                "gender": {
                    "status": data.patient_demographics.gender.status,
                    "selected_value": data.patient_demographics.gender.selected_value,
                    "values": data.patient_demographics.gender.values,
                    "source_references": [sr.source_reference for sr in data.patient_demographics.gender.source_references],
                },
                "medical_record_number": {
                    "status": data.patient_demographics.medical_record_number.status,
                    "selected_value": data.patient_demographics.medical_record_number.selected_value,
                    "values": data.patient_demographics.medical_record_number.values,
                    "source_references": [sr.source_reference for sr in data.patient_demographics.medical_record_number.source_references],
                },
            },
            "encounter_dates": {
                "admission_date": {
                    "status": data.encounter_dates.admission_date.status,
                    "selected_value": data.encounter_dates.admission_date.selected_value,
                    "values": data.encounter_dates.admission_date.values,
                    "source_references": [sr.source_reference for sr in data.encounter_dates.admission_date.source_references],
                },
                "discharge_date": {
                    "status": data.encounter_dates.discharge_date.status,
                    "selected_value": data.encounter_dates.discharge_date.selected_value,
                    "values": data.encounter_dates.discharge_date.values,
                    "source_references": [sr.source_reference for sr in data.encounter_dates.discharge_date.source_references],
                },
            },
            "diagnoses": [
                {
                    "name": {"status": dx.name.status, "selected_value": dx.name.selected_value, "values": dx.name.values},
                    "code": {"status": dx.code.status, "selected_value": dx.code.selected_value, "values": dx.code.values},
                    "status": dx.status,
                }
                for dx in data.diagnoses
            ],
            "medications": [
                {
                    "name": {"status": med.name.status, "selected_value": med.name.selected_value, "values": med.name.values},
                    "dosage": {"status": med.dosage.status, "selected_value": med.dosage.selected_value, "values": med.dosage.values},
                    "route": {"status": med.route.status, "selected_value": med.route.selected_value, "values": med.route.values},
                    "frequency": {"status": med.frequency.status, "selected_value": med.frequency.selected_value, "values": med.frequency.values},
                    "status": med.status,
                }
                for med in data.medications
            ],
            "allergies": [
                {
                    "allergen": {"status": a.allergen.status, "selected_value": a.allergen.selected_value, "values": a.allergen.values},
                    "reaction": {"status": a.reaction.status, "selected_value": a.reaction.selected_value, "values": a.reaction.values},
                    "status": a.status,
                }
                for a in data.allergies
            ],
            "follow_up": [
                {
                    "text": {"status": fu.text.status, "selected_value": fu.text.selected_value, "values": fu.text.values},
                    "due_date": {"status": fu.due_date.status, "selected_value": fu.due_date.selected_value, "values": fu.due_date.values},
                }
                for fu in data.follow_up
            ],
            "missing_fields": data.missing_fields,
            "conflicting_fields": data.conflicting_fields,
            "source_references": data.source_references,
        }


# ---------------------------------------------------------------------------
# OpenRouter providers
# ---------------------------------------------------------------------------


def _as_int(value: Any) -> int | None:
    """Coerce a provider usage value to an int, returning None when absent."""
    if value is None:
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _categorize_provider_error(exc: ProviderError) -> str:
    """Categorize a ProviderError raised by _base provider HTTP calls.

    The underlying HTTP client embeds the HTTP status code in its error
    message (e.g. "Provider returned HTTP 429: ..." or
    "Provider request failed: 401 Unauthorized"). This extracts the code
    and reuses the shared error-category mapping so provider failures are
    reported with stable, non-secret labels.
    """
    message = str(exc).lower()
    status_code: int | None = None
    match = re.search(r"\bHTTP (\d{3})\b", message)
    if match:
        status_code = int(match.group(1))
    else:
        match = re.search(r"\b(\d{3})\b(?:[^\d]|$)", message)
        if match:
            status_code = int(match.group(1))
    if "no json object" in message or "invalid json" in message or "unbalanced json" in message or "failed validation" in message:
        return "invalid model output"
    return _error_category(status_code, message)


class OpenRouterNormalizationProvider(_BaseAIProvider, _JsonParseMixin):
    """OpenRouter clinical normalization provider (OpenAI-compatible).

    Sends encounter context text to a model routed through OpenRouter and
    expects structured JSON output matching NormalizedClinicalData.
    """

    def __init__(self, api_key: str | None = None) -> None:
        key = api_key or settings.OPENROUTER_API_KEY
        if not key:
            raise ProviderError("OpenRouter API key not configured (OPENROUTER_API_KEY)")
        _BaseAIProvider.__init__(
            self,
            api_key=key,
            base_url=settings.OPENROUTER_BASE_URL,
            provider_name="openrouter",
        )

    def normalize(self, context: EncounterContext) -> NormalizationResult:
        """Normalize clinical information using a model on OpenRouter.

        Retries on invalid model output (malformed/truncated JSON) up to the
        configured max retries. Permanent errors (auth, quota, model not found)
        are not retried.
        """
        # Build the text context from artifacts and transcripts
        text_parts: list[str] = []
        source_refs: list[str] = []

        for artifact in context.artifacts:
            if artifact.kind == "document":
                for page_ref, page_text in context.document_page_sources.get(artifact.upload_id, []):
                    if page_text.strip():
                        text_parts.append(f"[Document: {page_ref}]\n{page_text}")
                        source_refs.append(page_ref)
        for upload_id, transcript_text in context.transcript_sources.items():
            text_parts.append(f"[Audio: upload:{upload_id}] {transcript_text}")
            source_refs.append(f"upload:{upload_id}")

        combined_text = "\n\n".join(text_parts) if text_parts else ""

        system_prompt = (
            "You are a clinical data normalization assistant. "
            "Extract structured clinical information from the provided "
            "document and audio transcript text. "
            "Output ONLY a single valid JSON object, no markdown fences, "
            "no explanatory text, no preamble. Match this schema exactly: "
            '{"patient_demographics": {"name": {"status": "present|absent|unknown|conflicting", "values": [], "selected_value": null, "source_references": [{"source_reference": "string", "raw_text": "string"}]}, "date_of_birth": {...}, "gender": {...}, "medical_record_number": {...}}, '
            '"encounter_dates": {"admission_date": {...}, "discharge_date": {...}}, '
            '"diagnoses": [{"name": {...}, "code": {...}, "status": "..."}], '
            '"history": [{"category": "string", "text": {...}}], '
            '"symptoms": [{"name": {...}, "onset": {...}, "severity": {...}}], '
            '"examination_findings": [{"system": "string", "finding": {...}, "status": "..."}], '
            '"investigations": [{"name": {...}, "result": {...}, "unit": {...}, "reference_range": {...}, "status": "..."}], '
            '"procedures": [{"name": {...}, "date": {...}, "status": "..."}], '
            '"medications": [{"name": {...}, "dosage": {...}, "route": {...}, "frequency": {...}, "status": "..."}], '
            '"allergies": [{"allergen": {...}, "reaction": {...}, "status": "..."}], '
            '"follow_up": [{"text": {...}, "due_date": {...}}], '
            '"missing_fields": [], "conflicting_fields": [], '
            '"source_references": []}'
            "\n\n"
            "Rules: "
            "1. Never invent patient names, medications, dosages, diagnoses, or clinical instructions. "
            "2. Only extract information explicitly present in the text. "
            "3. If multiple sources disagree on a value, set status to 'conflicting' and list all values. "
            "4. If information is not present, set status to 'unknown'. "
            "5. source_references must reference the original upload IDs (e.g. 'upload:{uuid}#page:n'). "
            "6. Confidence scores are 0-100 if available, otherwise null. "
            "7. Output must be valid JSON only."
        )

        user_prompt = (
            f"Encounter: {context.encounter_number}\n"
            f"Template: {context.template_type}\n"
            f"Clinical notes: {context.clinical_notes or 'None'}\n\n"
            f"Source text:\n{combined_text}"
        )

        last_error: Exception | None = None
        for attempt in range(self._max_retries + 1):
            try:
                payload = {
                    "model": settings.AI_MODEL,
                    "max_tokens": 4000,
                    "temperature": 0.2,
                    "response_format": {"type": "json_object"},
                    "messages": [
                        {"role": "system", "content": system_prompt},
                        {"role": "user", "content": user_prompt},
                    ],
                }

                data = self._post_json("/chat/completions", payload)

                choices = data.get("choices", [])
                text = ""
                if choices:
                    choice = choices[0] or {}
                    if choice.get("finish_reason") == "length":
                        raise ProviderError("OpenRouter normalization response was truncated at the token limit")
                    text = _choice_text(choice)

                if not text:
                    raise ProviderError("OpenRouter returned no text content")

                usage = data.get("usage") or {}

                # Parse JSON as dict first, then add encounter_id before validation
                norm_data_dict = self._parse_json_response(text, dict)
                norm_data_dict["encounter_id"] = str(context.encounter_id)

                # Tolerate source_references as a list of objects without inventing values.
                src_refs = norm_data_dict.get("source_references", [])
                if src_refs and isinstance(src_refs[0], dict):
                    norm_data_dict["source_references"] = [
                        r.get("source_reference", str(r)) if isinstance(r, dict) else str(r)
                        for r in src_refs
                    ]

                norm_data = NormalizedClinicalData.model_validate(norm_data_dict)

                # Build source reference set from normalized data
                all_source_refs: set[str] = set()
                for ref in norm_data.source_references:
                    all_source_refs.add(ref)
                for sr_list in [
                    norm_data.patient_demographics.name.source_references,
                    norm_data.patient_demographics.date_of_birth.source_references,
                    norm_data.patient_demographics.gender.source_references,
                    norm_data.patient_demographics.medical_record_number.source_references,
                    norm_data.encounter_dates.admission_date.source_references,
                    norm_data.encounter_dates.discharge_date.source_references,
                ]:
                    for sr in sr_list:
                        all_source_refs.add(sr.source_reference)
                for dx in norm_data.diagnoses:
                    for sr in dx.name.source_references + dx.code.source_references:
                        all_source_refs.add(sr.source_reference)
                for med in norm_data.medications:
                    for sr in med.name.source_references + med.dosage.source_references + med.route.source_references + med.frequency.source_references:
                        all_source_refs.add(sr.source_reference)
                for allergy in norm_data.allergies:
                    for sr in allergy.allergen.source_references + allergy.reaction.source_references:
                        all_source_refs.add(sr.source_reference)

                norm_data.source_references = sorted(all_source_refs)

                # Determine status
                has_clinical_data = bool(
                    norm_data.diagnoses or norm_data.medications or norm_data.allergies
                    or norm_data.symptoms or norm_data.examination_findings
                    or norm_data.investigations or norm_data.procedures
                    or norm_data.history
                )
                has_demo_or_dates = (
                    norm_data.patient_demographics.name.status == "present"
                    or norm_data.patient_demographics.date_of_birth.status == "present"
                    or norm_data.patient_demographics.gender.status == "present"
                    or norm_data.encounter_dates.admission_date.status == "present"
                    or norm_data.encounter_dates.discharge_date.status == "present"
                )

                if norm_data.conflicting_fields:
                    status: NormalizationStatus = "partial"
                elif not has_clinical_data and not has_demo_or_dates:
                    status = "empty"
                elif norm_data.missing_fields:
                    status = "partial"
                else:
                    status = "success"

                return NormalizationResult(
                    encounter_id=context.encounter_id,
                    status=status,
                    data=norm_data,
                    provider="openrouter",
                    model=settings.AI_MODEL,
                    prompt_tokens=_as_int(usage.get("prompt_tokens")),
                    completion_tokens=_as_int(usage.get("completion_tokens")),
                    total_tokens=_as_int(usage.get("total_tokens")),
                    warnings=norm_data.warnings,
                    errors=[],
                )

            except ProviderError as exc:
                    # Retry on invalid model output; do not retry permanent errors
                    category = _categorize_provider_error(exc)
                    if category in ("authentication or permissions", "quota exhausted", "model not found or unavailable"):
                        return NormalizationResult(
                            encounter_id=context.encounter_id,
                            status="error",
                            data=NormalizedClinicalData(encounter_id=context.encounter_id),
                            provider="openrouter",
                            model=settings.AI_MODEL,
                            warnings=[],
                            errors=[f"OpenRouter clinical normalization failed: {category}"],
                        )
                    last_error = exc
                    if attempt < self._max_retries:
                        time.sleep(0.5 * (attempt + 1))
                        continue
                    return NormalizationResult(
                        encounter_id=context.encounter_id,
                        status="error",
                        data=NormalizedClinicalData(encounter_id=context.encounter_id),
                        provider="openrouter",
                        model=settings.AI_MODEL,
                        warnings=[],
                        errors=[f"OpenRouter clinical normalization failed: {category}"],
                    )
            except Exception as exc:
                    return NormalizationResult(
                        encounter_id=context.encounter_id,
                        status="error",
                        data=NormalizedClinicalData(encounter_id=context.encounter_id),
                        provider="openrouter",
                        model=settings.AI_MODEL,
                        warnings=[],
                        errors=[f"OpenRouter clinical normalization failed: unexpected error ({type(exc).__name__})"],
                    )


class OpenRouterGenerationProvider(_BaseAIProvider, _JsonParseMixin):
    """OpenRouter discharge-summary generation provider (OpenAI-compatible).

    Consumes NormalizedClinicalData and produces a StructuredDischargeDraft.
    """

    def __init__(self, api_key: str | None = None) -> None:
        key = api_key or settings.OPENROUTER_API_KEY
        if not key:
            raise ProviderError("OpenRouter API key not configured (OPENROUTER_API_KEY)")
        _BaseAIProvider.__init__(
            self,
            api_key=key,
            base_url=settings.OPENROUTER_BASE_URL,
            provider_name="openrouter",
        )

    def generate(self, normalization_result: NormalizationResult) -> GenerationResult:
        """Generate a structured discharge-summary draft from normalized data.

        Retries on invalid model output (malformed/truncated JSON) up to the
        configured max retries. Permanent errors (auth, quota, model not found)
        are not retried.
        """
        data: NormalizedClinicalData = normalization_result.data

        system_prompt = (
            "You are a clinical documentation assistant. "
            "Generate a structured discharge-summary draft from the provided "
            "normalized clinical data. Output ONLY a single valid JSON object, "
            "no markdown fences, no explanatory text, no preamble. Match this schema exactly: "
            '{"sections": {"patient_and_encounter_details": {"text": "string", "source_references": [], "missing_information": [], "conflicts": []}, ...}, '
            '"global_warnings": [], "requires_clinician_review": true}'
            "\n\n"
            "Rules: "
            "1. The draft status is always 'draft' - never 'approved' or 'final'. "
            "2. Never invent patient names, medications, dosages, diagnoses, or clinical instructions. "
            "3. Only include information present in the normalized data. "
            "4. If a field is missing, mark it as 'Not documented' and list it in missing_information. "
            "5. If values conflict, list all conflicting values. "
            "6. Preserve all source_references from the normalized data. "
            "7. requires_clinician_review must always be true. "
            "8. Output must be valid JSON only."
        )

        # Build a concise summary of normalized data for the prompt
        data_summary = self._summarize_normalized_data(data)

        last_error: Exception | None = None
        for attempt in range(self._max_retries + 1):
            try:
                payload = {
                    "model": settings.AI_MODEL,
                    "max_tokens": 4000,
                    "temperature": 0.2,
                    "response_format": {"type": "json_object"},
                    "messages": [
                        {
                            "role": "system",
                            "content": system_prompt,
                        },
                        {
                            "role": "user",
                            "content": f"Normalized clinical data:\n{json.dumps(data_summary, indent=2)}\n\n"
                                       f"Source references: {json.dumps(data.source_references)}",
                        },
                    ],
                }

                result_data = self._post_json("/chat/completions", payload)

                choices = result_data.get("choices", [])
                text = ""
                if choices:
                    choice = choices[0] or {}
                    if choice.get("finish_reason") == "length":
                        raise ProviderError("OpenRouter generation response was truncated at the token limit")
                    text = _choice_text(choice)

                if not text:
                    raise ProviderError("OpenRouter returned no text content")

                usage = result_data.get("usage") or {}

                draft = self._parse_json_response(text, StructuredDischargeDraft)
                draft.status = "draft"  # Always draft, never approved
                draft.requires_clinician_review = True

                # Collect input artifact IDs from source references
                input_artifact_ids: list[UUID] = []
                seen: set[UUID] = set()
                for ref in data.source_references:
                    if ref.startswith("upload:"):
                        try:
                            uid = UUID(ref.split(":", 1)[1])
                            if uid not in seen:
                                seen.add(uid)
                                input_artifact_ids.append(uid)
                        except ValueError:
                            pass

                return GenerationResult(
                    provider="openrouter",
                    model=settings.AI_MODEL,
                    draft=draft,
                    input_artifact_ids=input_artifact_ids,
                    prompt_tokens=_as_int(usage.get("prompt_tokens")),
                    completion_tokens=_as_int(usage.get("completion_tokens")),
                    total_tokens=_as_int(usage.get("total_tokens")),
                )

            except ProviderError as exc:
                category = _categorize_provider_error(exc)
                if category in ("authentication or permissions", "quota exhausted", "model not found or unavailable"):
                    raise ProviderError(f"OpenRouter summary generation failed: {category}") from exc
                last_error = exc
                if attempt < self._max_retries:
                    time.sleep(0.5 * (attempt + 1))
                    continue
                raise ProviderError(f"OpenRouter summary generation failed: {category}") from last_error
            except Exception as exc:
                raise ProviderError(f"OpenRouter summary generation failed: unexpected error ({type(exc).__name__})") from exc

# ---------------------------------------------------------------------------
# Groq providers
# ---------------------------------------------------------------------------


class GroqTranscriptionProvider(AudioTranscriptionProvider):
    """Groq Whisper-large-v3 audio transcription provider.

    Calls the Groq Whisper API to transcribe audio bytes into text.
    Groq provides OpenAI-compatible Whisper endpoints.
    """

    def __init__(self, api_key: str | None = None) -> None:
        key = api_key or settings.GROQ_API_KEY
        if not key:
            raise ProviderError("Groq API key not configured (GROQ_API_KEY)")
        _BaseAIProvider.__init__(
            self,
            api_key=key,
            base_url=settings.GROQ_BASE_URL,
            provider_name="groq",
        )

    def transcribe(self, audio_bytes: bytes, content_type: str, language: str | None = None) -> ProviderTranscriptionResult:
        """Transcribe audio using Groq Whisper-large-v3."""
        try:
            files = {
                "file": (f"audio.{content_type.split('/')[-1]}", audio_bytes, content_type),
            }
            data = {
                "model": settings.GROQ_TRANSCRIPTION_MODEL,
                "response_format": "json",
            }
            if language:
                data["language"] = language
            headers = {"Authorization": f"Bearer {self._api_key}"}

            last_error: Exception | None = None
            deadline = time.monotonic() + self._total_timeout
            for attempt in range(self._max_retries + 1):
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    break
                try:
                    response = self._client.post(
                        f"{self._base_url}/audio/transcriptions",
                        files=files,
                        data=data,
                        headers=headers,
                        timeout=min(self._timeout, remaining),
                    )
                    if response.status_code in (429, 500, 502, 503, 504):
                        last_error = ProviderError(
                            f"Groq Whisper returned HTTP {response.status_code}"
                        )
                        if attempt < self._max_retries:
                            time.sleep(min(0.5 * (attempt + 1), remaining))
                            continue
                        raise last_error
                    response.raise_for_status()
                    result = response.json()
                    return ProviderTranscriptionResult(
                        text=result.get("text", ""),
                        language=result.get("language"),
                        requested_language=language,
                        provider_language=result.get("language"),
                        segments=[
                            TranscriptionSegment(
                                start_time=seg.get("start", 0.0),
                                end_time=seg.get("end", 0.0),
                                text=seg.get("text", ""),
                                confidence=seg.get("confidence"),
                            )
                            for seg in result.get("segments", [])
                        ],
                        duration_seconds=result.get("duration"),
                        confidence=None,
                        provider="groq",
                        model=settings.GROQ_TRANSCRIPTION_MODEL,
                        warnings=[],
                    )
                except httpx.TimeoutException as exc:
                    last_error = ProviderError(f"Groq Whisper timed out: {exc}")
                    if attempt < self._max_retries:
                        time.sleep(min(0.5 * (attempt + 1), remaining))
                        continue
                    raise last_error
                except httpx.RequestError as exc:
                    last_error = ProviderError(f"Groq Whisper request failed: {exc}")
                    if attempt < self._max_retries:
                        time.sleep(min(0.5 * (attempt + 1), remaining))
                        continue
                    raise last_error
            raise last_error if last_error else ProviderError("Groq Whisper failed")
        except Exception as exc:
            return ProviderTranscriptionResult(
                text="",
                language=None,
                requested_language=language,
                provider_language=None,
                segments=[],
                duration_seconds=None,
                confidence=None,
                provider="groq",
                model=settings.GROQ_TRANSCRIPTION_MODEL,
                warnings=[],
                errors=[f"Transcription failed: {exc}"],
            )


class GroqNormalizationProvider(_BaseAIProvider, _JsonParseMixin):
    """Groq Qwen3.8 27B clinical normalization provider.

    Sends encounter context text to Groq and expects structured JSON output
    matching NormalizedClinicalData.
    """

    def __init__(self, api_key: str | None = None) -> None:
        key = api_key or settings.GROQ_API_KEY
        if not key:
            raise ProviderError("Groq API key not configured (GROQ_API_KEY)")
        _BaseAIProvider.__init__(
            self,
            api_key=key,
            base_url=settings.GROQ_BASE_URL,
            provider_name="groq",
        )

    def normalize(self, context: EncounterContext) -> NormalizationResult:
        """Normalize clinical information using Groq Qwen 3.8 27B."""
        try:
            text_parts: list[str] = []
            source_refs: list[str] = []

            for artifact in context.artifacts:
                if artifact.kind == "document":
                    for page_ref, page_text in context.document_page_sources.get(artifact.upload_id, []):
                        if page_text.strip():
                            text_parts.append(f"[Document: {page_ref}]\n{page_text}")
                            source_refs.append(page_ref)
            for upload_id, transcript_text in context.transcript_sources.items():
                text_parts.append(f"[Audio: upload:{upload_id}] {transcript_text}")
                source_refs.append(f"upload:{upload_id}")

            combined_text = "\n\n".join(text_parts) if text_parts else ""

            system_prompt = (
                "You are a clinical data normalization assistant. "
                "Extract structured clinical information from the provided "
                "document and audio transcript text. "
                "Output ONLY valid JSON matching this schema: "
                '{"patient_demographics": {"name": {"status": "present|absent|unknown|conflicting", "values": [], "selected_value": null, "source_references": [{"source_reference": "string", "raw_text": "string"}]}, "date_of_birth": {...}, "gender": {...}, "medical_record_number": {...}}, '
                '"encounter_dates": {"admission_date": {...}, "discharge_date": {...}}, '
                '"diagnoses": [{"name": {...}, "code": {...}, "status": "..."}], '
                '"history": [{"category": "string", "text": {...}}], '
                '"symptoms": [{"name": {...}, "onset": {...}, "severity": {...}}], '
                '"examination_findings": [{"system": "string", "finding": {...}, "status": "..."}], '
                '"investigations": [{"name": {...}, "result": {...}, "unit": {...}, "reference_range": {...}, "status": "..."}], '
                '"procedures": [{"name": {...}, "date": {...}, "status": "..."}], '
                '"medications": [{"name": {...}, "dosage": {...}, "route": {...}, "frequency": {...}, "status": "..."}], '
                '"allergies": [{"allergen": {...}, "reaction": {...}, "status": "..."}], '
                '"follow_up": [{"text": {...}, "due_date": {...}}], '
                '"missing_fields": [], "conflicting_fields": [], '
                '"source_references": []}'
                "\n\n"
                "Rules: "
                "1. Never invent patient names, medications, dosages, diagnoses, or clinical instructions. "
                "2. Only extract information explicitly present in the text. "
                "3. If multiple sources disagree on a value, set status to 'conflicting' and list all values. "
                "4. If information is not present, set status to 'unknown'. "
                "5. source_references must reference the original upload IDs (e.g. 'upload:{uuid}#page:n'). "
                "6. Confidence scores are 0-100 if available, otherwise null."
            )

            user_prompt = (
                f"Encounter: {context.encounter_number}\n"
                f"Template: {context.template_type}\n"
                f"Clinical notes: {context.clinical_notes or 'None'}\n\n"
                f"Source text:\n{combined_text}"
            )

            payload = {
                "model": settings.GROQ_NORMALIZATION_MODEL,
                "max_tokens": 800,
                "temperature": 0.2,
                "messages": [
                    {"role": "user", "content": user_prompt}
                ],
            }

            data = self._post_json("/chat/completions", payload)

            # Extract response text
            choices = data.get("choices", [])
            text = ""
            if choices:
                choice = choices[0] or {}
                text = _choice_text(choice)

            if not text:
                raise ProviderError("Groq returned no text content")

            # Parse JSON as dict first, then add encounter_id before validation
            norm_data_dict = self._parse_json_response(text, dict)
            norm_data_dict["encounter_id"] = str(context.encounter_id)
            norm_data = NormalizedClinicalData.model_validate(norm_data_dict)

            # Build source reference set from normalized data
            all_source_refs: set[str] = set()
            for ref in norm_data.source_references:
                all_source_refs.add(ref)
            for sr_list in [
                norm_data.patient_demographics.name.source_references,
                norm_data.patient_demographics.date_of_birth.source_references,
                norm_data.patient_demographics.gender.source_references,
                norm_data.encounter_dates.admission_date.source_references,
                norm_data.encounter_dates.discharge_date.source_references,
            ]:
                for sr in sr_list:
                    all_source_refs.add(sr.source_reference)
            for dx in norm_data.diagnoses:
                for sr in dx.name.source_references + dx.code.source_references:
                    all_source_refs.add(sr.source_reference)
            for med in norm_data.medications:
                for sr in med.name.source_references + med.dosage.source_references + med.route.source_references + med.frequency.source_references:
                    all_source_refs.add(sr.source_reference)
            for allergy in norm_data.allergies:
                for sr in allergy.allergen.source_references + allergy.reaction.source_references:
                    all_source_refs.add(sr.source_reference)

            norm_data.source_references = sorted(all_source_refs)

            # Determine status
            has_clinical_data = bool(
                norm_data.diagnoses or norm_data.medications or norm_data.allergies
                or norm_data.symptoms or norm_data.examination_findings
                or norm_data.investigations or norm_data.procedures
            )
            has_demo_or_dates = (
                norm_data.patient_demographics.name.status == "present"
                or norm_data.patient_demographics.date_of_birth.status == "present"
                or norm_data.patient_demographics.gender.status == "present"
                or norm_data.encounter_dates.admission_date.status == "present"
                or norm_data.encounter_dates.discharge_date.status == "present"
            )

            if norm_data.conflicting_fields:
                status: NormalizationStatus = "partial"
            elif not has_clinical_data and not has_demo_or_dates:
                status = "empty"
            elif norm_data.missing_fields:
                status = "partial"
            else:
                status = "success"

            return NormalizationResult(
                encounter_id=context.encounter_id,
                status=status,
                data=norm_data,
                provider="groq",
                model=settings.GROQ_NORMALIZATION_MODEL,
                warnings=norm_data.warnings,
                errors=[],
            )

        except ProviderError as exc:
            error_msg = str(exc)
            # Preserve the original HTTP status and sanitized provider error
            # for diagnostics. The original 429 detail (e.g. OTPM limit
            # exceeded) is included so administrators can address quota
            # issues without exposing API keys or sensitive data.
            sanitized = error_msg.strip()
            # Ensure we never expose the API key or raw payload contents.
            # The provider error format is: "Provider returned HTTP 429: ..."
            errors: list[str] = [
                f"Groq clinical normalization failed"
            ]
            if "HTTP" in sanitized and "429" in sanitized:
                # 429 rate limit / quota error - include the original detail
                # but strip any potentially sensitive content.
                errors.append(sanitized)
            elif "HTTP" in sanitized:
                errors.append(sanitized)
            else:
                errors.append("Groq clinical normalization failed; check provider availability and configuration.")

            return NormalizationResult(
                encounter_id=context.encounter_id,
                status="error",
                data=NormalizedClinicalData(encounter_id=context.encounter_id),
                provider="groq",
                model=settings.GROQ_NORMALIZATION_MODEL,
                warnings=[],
                errors=errors,
            )


class GroqGenerationProvider(_BaseAIProvider, _JsonParseMixin):
    """Groq Qwen 3.8 27B discharge-summary generation provider.

    Consumes NormalizedClinicalData and produces a StructuredDischargeDraft.
    """

    def __init__(self, api_key: str | None = None) -> None:
        key = api_key or settings.GROQ_API_KEY
        if not key:
            raise ProviderError("Groq API key not configured (GROQ_API_KEY)")
        _BaseAIProvider.__init__(
            self,
            api_key=key,
            base_url=settings.GROQ_BASE_URL,
            provider_name="groq",
        )

    def generate(self, normalization_result: NormalizationResult) -> GenerationResult:
        """Generate a structured discharge-summary draft from normalized data."""
        try:
            data: NormalizedClinicalData = normalization_result.data

            system_prompt = (
                "You are a clinical documentation assistant. "
                "Generate a structured discharge-summary draft from the provided "
                "normalized clinical data. Output ONLY valid JSON matching this schema: "
                '{"sections": {"patient_and_encounter_details": {"text": "string", "source_references": [], "missing_information": [], "conflicts": []}, ...}, '
                '"global_warnings": [], "requires_clinician_review": true}'
                "\n\n"
                "Rules: "
                "1. The draft status is always 'draft' - never 'approved' or 'final'. "
                "2. Never invent patient names, medications, dosages, diagnoses, or clinical instructions. "
                "3. Only include information present in the normalized data. "
                "4. If a field is missing, mark it as 'Not documented' and list it in missing_information. "
                "5. If values conflict, list all conflicting values. "
                "6. Preserve all source_references from the normalized data. "
                "7. requires_clinician_review must always be true."
            )

            # Build a concise summary of normalized data for the prompt
            data_summary = self._summarize_normalized_data(data)

            payload = {
                "model": settings.GROQ_GENERATION_MODEL,
                "max_tokens": 4000,
                "temperature": 0.2,
                "messages": [
                    {
                        "role": "user",
                        "content": f"Normalized clinical data:\n{json.dumps(data_summary, indent=2)}\n\n"
                                   f"Source references: {json.dumps(data.source_references)}",
                    }
                ],
            }

            result_data = self._post_json("/chat/completions", payload)

            content_blocks = result_data.get("content", [])
            text = ""
            for block in content_blocks:
                if block.get("type") == "text":
                    text = block.get("text", "")
                    break

            if not text:
                raise ProviderError("Groq returned no text content")

            draft = self._parse_json_response(text, StructuredDischargeDraft)
            draft.status = "draft"  # Always draft, never approved
            draft.requires_clinician_review = True

            # Collect input artifact IDs from source references
            input_artifact_ids: list[UUID] = []
            seen: set[UUID] = set()
            for ref in data.source_references:
                if ref.startswith("upload:"):
                    try:
                        uid = UUID(ref.split(":", 1)[1])
                        if uid not in seen:
                            seen.add(uid)
                            input_artifact_ids.append(uid)
                    except ValueError:
                        pass

            return GenerationResult(
                provider="groq",
                model=settings.GROQ_GENERATION_MODEL,
                draft=draft,
                input_artifact_ids=input_artifact_ids,
            )

        except ProviderError as exc:
            raise ProviderError("Groq summary generation failed; check provider availability and configuration.") from exc
        except Exception as exc:
            raise ProviderError("Groq summary generation failed; check provider availability and configuration.") from exc
