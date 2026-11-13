from __future__ import annotations

import json
from unittest.mock import patch
from uuid import UUID, uuid4

import httpx
import pytest

from app.core.config import settings
from app.services.ai.contracts import EncounterContext, SourceArtifact
from app.services.ai.dependencies import get_generation_service, get_normalization_service, get_transcription_service
from app.services.ai.mock_transcription_provider import MockTranscriptionProvider
from app.services.ai.normalization_contracts import (
    NormalizedClinicalData,
    NormalizedValue,
    PatientDemographics,
    SourceReference,
)
from app.services.ai.normalization_service import MockNormalizationService
from app.services.ai.providers_real import (
    AnthropicGenerationProvider,
    AnthropicNormalizationProvider,
    OpenAITranscriptionProvider,
    OpenRouterGenerationProvider,
    OpenRouterNormalizationProvider,
    ProviderError,
)
from app.services.ai.transcription_contracts import (
    ProviderTranscriptionResult,
    TranscriptionSegment,
)


def _mock_transport(response_json: dict, status_code: int = 200) -> httpx.MockTransport:
    """Create an httpx MockTransport returning the given JSON response."""

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(status_code, json=response_json, request=request)

    return httpx.MockTransport(handler)


def _timeout_transport() -> httpx.MockTransport:
    """Create an httpx MockTransport that always raises a timeout."""

    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.TimeoutException("read timed out", request=request)

    return httpx.MockTransport(handler)


def test_openai_transcription_successful():
    """A successful Whisper transcription returns a valid TranscriptionResult."""
    provider = OpenAITranscriptionProvider(api_key="test-openai-key")
    audio_bytes = b"fake audio bytes"

    response_json = {
        "text": "Patient was admitted on March 10 with pneumonia.",
        "language": "en",
        "duration": 120.5,
        "segments": [
            {"start": 0.0, "end": 60.0, "text": "Patient was admitted on March 10"},
            {"start": 60.0, "end": 120.5, "text": "with pneumonia."},
        ],
    }

    with provider._client as client:
        client._transport = _mock_transport(response_json)
        result = provider.transcribe(audio_bytes=audio_bytes, content_type="audio/wav")

    assert result.text == "Patient was admitted on March 10 with pneumonia."
    assert result.language == "en"
    assert result.duration_seconds == 120.5
    assert result.provider == "openai"
    assert result.model == "whisper-1"
    assert len(result.segments) == 2
    assert result.segments[0].text == "Patient was admitted on March 10"
    assert result.segments[0].start_time == 0.0
    assert result.segments[1].text == "with pneumonia."
    assert result.warnings == []


def test_openai_transcription_empty_text():
    """An empty transcription response returns empty text."""
    provider = OpenAITranscriptionProvider(api_key="test-openai-key")

    response_json = {"text": "", "language": "en", "duration": 0.0, "segments": []}

    with provider._client as client:
        client._transport = _mock_transport(response_json)
        result = provider.transcribe(audio_bytes=b"fake", content_type="audio/wav")

    assert result.text == ""
    assert result.language == "en"
    assert result.duration_seconds == 0.0
    assert len(result.segments) == 0


def test_openai_transcription_provider_error():
    """A provider error is captured in the result errors list."""
    provider = OpenAITranscriptionProvider(api_key="test-openai-key")

    response_json = {"error": {"message": "Invalid API key"}}

    with provider._client as client:
        client._transport = _mock_transport(response_json, status_code=401)
        result = provider.transcribe(audio_bytes=b"fake", content_type="audio/wav")

    assert result.text == ""
    assert len(result.errors) > 0
    assert result.provider == "openai"


def test_openai_transcription_missing_api_key():
    """Constructing without an API key raises ProviderError."""
    with patch.object(settings, "AI_OPENAI_API_KEY", ""):
        with pytest.raises(ProviderError, match="API key not configured"):
            OpenAITranscriptionProvider(api_key=None)


def _make_encounter_context() -> EncounterContext:
    """Create a minimal EncounterContext for testing."""
    return EncounterContext(
        tenant_id=uuid4(),
        encounter_id=uuid4(),
        patient_id=uuid4(),
        encounter_number="ENC-TEST-1",
        template_type="standard",
        artifacts=[
            SourceArtifact(
                upload_id=uuid4(),
                kind="document",
                filename="note.pdf",
                content_type="application/pdf",
                status="clean",
                source_reference="upload:550e8400-e29b-41d4-a716-446655440000",
                storage_key=None,
            )
        ],
        transcripts=["Patient DOB: 01/15/1980. Diagnosis: Pneumonia. Admission: 03/10/2026."],
        transcript_sources={},
        document_page_sources={},
        warnings=[],
    )


def test_anthropic_normalization_successful():
    """A successful Anthropic normalization returns a valid NormalizationResult."""
    provider = AnthropicNormalizationProvider(api_key="test-anthropic-key")
    context = _make_encounter_context()

    response_json = {
        "content": [
            {
                "type": "text",
                "text": json.dumps({
                    "patient_demographics": {
                        "name": {"status": "unknown", "values": [], "selected_value": None, "source_references": []},
                        "date_of_birth": {
                            "status": "present",
                            "values": ["01/15/1980"],
                            "selected_value": "01/15/1980",
                            "source_references": [
                                {"source_reference": "upload:550e8400-e29b-41d4-a716-446655440000#page:1", "raw_text": "Patient DOB: 01/15/1980."}
                            ],
                        },
                        "gender": {"status": "unknown", "values": [], "selected_value": None, "source_references": []},
                        "medical_record_number": {"status": "unknown", "values": [], "selected_value": None, "source_references": []},
                    },
                    "encounter_dates": {
                        "admission_date": {
                            "status": "present",
                            "values": ["03/10/2026"],
                            "selected_value": "03/10/2026",
                            "source_references": [
                                {"source_reference": "upload:550e8400-e29b-41d4-a716-446655440000#page:1", "raw_text": "Admission: 03/10/2026."}
                            ],
                        },
                        "discharge_date": {"status": "unknown", "values": [], "selected_value": None, "source_references": []},
                    },
                    "diagnoses": [
                        {
                            "name": {
                                "status": "present",
                                "values": ["Pneumonia"],
                                "selected_value": "Pneumonia",
                                "source_references": [
                                    {"source_reference": "upload:550e8400-e29b-41d4-a716-446655440000#page:1", "raw_text": "Diagnosis: Pneumonia."}
                                ],
                            },
                            "code": {"status": "unknown", "values": [], "selected_value": None, "source_references": []},
                            "status": "present",
                        },
                    ],
                    "history": [],
                    "symptoms": [],
                    "examination_findings": [],
                    "investigations": [],
                    "procedures": [],
                    "medications": [],
                    "allergies": [],
                    "follow_up": [],
                    "missing_fields": ["patient_demographics.name", "encounter_dates.discharge_date"],
                    "conflicting_fields": [],
                    "source_references": ["upload:550e8400-e29b-41d4-a716-446655440000#page:1"],
                    "warnings": [],
                }),
            }
        ],
    }

    with provider._client as client:
        client._transport = _mock_transport(response_json)
        result = provider.normalize(context)

    assert result.status == "partial"
    assert result.provider == "anthropic"
    assert result.model == "claude-3-sonnet-20240229"
    assert result.data.encounter_id == context.encounter_id
    assert result.data.patient_demographics.date_of_birth.status == "present"
    assert result.data.patient_demographics.date_of_birth.selected_value == "01/15/1980"
    assert len(result.data.diagnoses) == 1
    assert result.data.diagnoses[0].name.selected_value == "Pneumonia"
    assert "patient_demographics.name" in result.data.missing_fields
    assert "encounter_dates.discharge_date" in result.data.missing_fields
    assert "upload:550e8400-e29b-41d4-a716-446655440000#page:1" in result.data.source_references


def test_anthropic_normalization_malformed_json():
    """Malformed JSON from the provider returns an error result."""
    provider = AnthropicNormalizationProvider(api_key="test-anthropic-key")
    context = _make_encounter_context()

    response_json = {"content": [{"type": "text", "text": "not valid json"}]}

    with provider._client as client:
        client._transport = _mock_transport(response_json)
        result = provider.normalize(context)

    assert result.status == "error"
    assert len(result.errors) > 0
    assert "Anthropic clinical normalization failed" in result.errors[0]


def test_anthropic_normalization_missing_api_key():
    """Constructing without an API key raises ProviderError."""
    with patch.object(settings, "AI_ANTHROPIC_API_KEY", ""):
        with pytest.raises(ProviderError, match="API key not configured"):
            AnthropicNormalizationProvider(api_key=None)


def test_anthropic_generation_successful():
    """A successful Anthropic generation returns a valid GenerationResult."""
    provider = AnthropicGenerationProvider(api_key="test-anthropic-key")

    norm_data = NormalizedClinicalData(encounter_id=uuid4())
    norm_result = type(
        "MockNormResult",
        (),
        {
            "encounter_id": norm_data.encounter_id,
            "status": "partial",
            "data": norm_data,
            "provider": "mock",
            "model": "mock-v1",
            "warnings": [],
            "errors": [],
        },
    )()

    response_json = {
        "content": [
            {
                "type": "text",
                "text": json.dumps({
                    "sections": {
                        "patient_and_encounter_details": {
                            "text": "Patient Name: Not documented. Date of Birth: Not documented.",
                            "source_references": [],
                            "missing_information": ["patient name", "date of birth"],
                            "conflicts": [],
                        },
                    },
                    "global_warnings": [],
                    "requires_clinician_review": True,
                }),
            }
        ],
    }

    with provider._client as client:
        client._transport = _mock_transport(response_json)
        result = provider.generate(norm_result)

    assert result.provider == "anthropic"
    assert result.model == "claude-3-sonnet-20240229"
    assert result.draft.status == "draft"
    assert result.draft.requires_clinician_review is True
    assert "patient_and_encounter_details" in result.draft.sections
    section = result.draft.sections["patient_and_encounter_details"]
    assert "Not documented" in section.text
    assert "patient name" in section.missing_information


def test_anthropic_generation_malformed_json():
    """Malformed JSON from the generation provider raises instead of returning fake draft content."""
    provider = AnthropicGenerationProvider(api_key="test-anthropic-key")

    norm_data = NormalizedClinicalData(encounter_id=uuid4())
    norm_result = type(
        "MockNormResult",
        (),
        {
            "encounter_id": norm_data.encounter_id,
            "status": "partial",
            "data": norm_data,
            "provider": "mock",
            "model": "mock-v1",
            "warnings": [],
            "errors": [],
        },
    )()

    response_json = {"content": [{"type": "text", "text": "broken json"}]}

    with provider._client as client:
        client._transport = _mock_transport(response_json)
        with pytest.raises(ProviderError, match="summary generation failed"):
            provider.generate(norm_result)


def test_anthropic_generation_missing_api_key():
    """Constructing without an API key raises ProviderError."""
    with patch.object(settings, "AI_ANTHROPIC_API_KEY", ""):
        with pytest.raises(ProviderError, match="API key not configured"):
            AnthropicGenerationProvider(api_key=None)


def test_provider_error_is_raisable():
    """ProviderError can be raised and caught."""
    with pytest.raises(ProviderError, match="test error"):
        raise ProviderError("test error")


def test_source_references_preserved_in_normalization():
    """Source references from input context are preserved in normalization output."""
    provider = AnthropicNormalizationProvider(api_key="test-anthropic-key")
    context = _make_encounter_context()

    upload_id = uuid4()
    page_ref = f"upload:{upload_id}#page:1"

    response_json = {
        "content": [
            {
                "type": "text",
                "text": json.dumps({
                    "patient_demographics": {
                        "name": {"status": "unknown", "values": [], "selected_value": None, "source_references": []},
                        "date_of_birth": {
                            "status": "present",
                            "values": ["01/15/1980"],
                            "selected_value": "01/15/1980",
                            "source_references": [
                                {"source_reference": page_ref, "raw_text": "Patient DOB: 01/15/1980."}
                            ],
                        },
                        "gender": {"status": "unknown", "values": [], "selected_value": None, "source_references": []},
                        "medical_record_number": {"status": "unknown", "values": [], "selected_value": None, "source_references": []},
                    },
                    "encounter_dates": {
                        "admission_date": {"status": "unknown", "values": [], "selected_value": None, "source_references": []},
                        "discharge_date": {"status": "unknown", "values": [], "selected_value": None, "source_references": []},
                    },
                    "diagnoses": [],
                    "history": [],
                    "symptoms": [],
                    "examination_findings": [],
                    "investigations": [],
                    "procedures": [],
                    "medications": [],
                    "allergies": [],
                    "follow_up": [],
                    "missing_fields": ["patient_demographics.name"],
                    "conflicting_fields": [],
                    "source_references": [page_ref],
                    "warnings": [],
                }),
            }
        ],
    }

    with provider._client as client:
        client._transport = _mock_transport(response_json)
        result = provider.normalize(context)

    assert page_ref in result.data.source_references
    assert result.data.patient_demographics.date_of_birth.source_references[0].source_reference == page_ref


# ---------------------------------------------------------------------------
# OpenRouter normalization provider tests
# ---------------------------------------------------------------------------


def _openrouter_normalization_response() -> dict:
    return {
        "choices": [
            {
                "message": {
                    "role": "assistant",
                    "content": json.dumps({
                        "patient_demographics": {
                            "name": {"status": "unknown", "values": [], "selected_value": None, "source_references": []},
                            "date_of_birth": {
                                "status": "present",
                                "values": ["01/15/1980"],
                                "selected_value": "01/15/1980",
                                "source_references": [
                                    {"source_reference": "upload:550e8400-e29b-41d4-a716-446655440000#page:1", "raw_text": "Patient DOB: 01/15/1980."}
                                ],
                            },
                            "gender": {"status": "unknown", "values": [], "selected_value": None, "source_references": []},
                            "medical_record_number": {"status": "unknown", "values": [], "selected_value": None, "source_references": []},
                        },
                        "encounter_dates": {
                            "admission_date": {
                                "status": "present",
                                "values": ["03/10/2026"],
                                "selected_value": "03/10/2026",
                                "source_references": [
                                    {"source_reference": "upload:550e8400-e29b-41d4-a716-446655440000#page:1", "raw_text": "Admission: 03/10/2026."}
                                ],
                            },
                            "discharge_date": {"status": "unknown", "values": [], "selected_value": None, "source_references": []},
                        },
                        "diagnoses": [
                            {
                                "name": {
                                    "status": "present",
                                    "values": ["Pneumonia"],
                                    "selected_value": "Pneumonia",
                                    "source_references": [
                                        {"source_reference": "upload:550e8400-e29b-41d4-a716-446655440000#page:1", "raw_text": "Diagnosis: Pneumonia."}
                                    ],
                                },
                                "code": {"status": "unknown", "values": [], "selected_value": None, "source_references": []},
                                "status": "present",
                            },
                        ],
                        "history": [],
                        "symptoms": [],
                        "examination_findings": [],
                        "investigations": [],
                        "procedures": [],
                        "medications": [],
                        "allergies": [],
                        "follow_up": [],
                        "missing_fields": ["patient_demographics.name", "encounter_dates.discharge_date"],
                        "conflicting_fields": [],
                        "source_references": ["upload:550e8400-e29b-41d4-a716-446655440000#page:1"],
                        "warnings": [],
                    }),
                }
            }
        ],
        "usage": {"prompt_tokens": 120, "completion_tokens": 80, "total_tokens": 200},
    }


def test_openrouter_normalization_successful():
    """A successful OpenRouter normalization returns a valid NormalizationResult."""
    provider = OpenRouterNormalizationProvider(api_key="test-openrouter-key")
    context = _make_encounter_context()

    with provider._client as client:
        client._transport = _mock_transport(_openrouter_normalization_response())
        result = provider.normalize(context)

    assert result.status == "partial"
    assert result.provider == "openrouter"
    assert result.model == settings.AI_MODEL
    assert result.data.encounter_id == context.encounter_id
    assert result.data.patient_demographics.date_of_birth.status == "present"
    assert result.data.patient_demographics.date_of_birth.selected_value == "01/15/1980"
    assert len(result.data.diagnoses) == 1
    assert result.data.diagnoses[0].name.selected_value == "Pneumonia"
    assert "patient_demographics.name" in result.data.missing_fields
    assert "encounter_dates.discharge_date" in result.data.missing_fields
    assert "upload:550e8400-e29b-41d4-a716-446655440000#page:1" in result.data.source_references
    # Token usage is reported without storing patient content.
    assert result.prompt_tokens == 120
    assert result.completion_tokens == 80
    assert result.total_tokens == 200


def test_openrouter_normalization_malformed_json():
    """Malformed JSON from OpenRouter returns an error result."""
    provider = OpenRouterNormalizationProvider(api_key="test-openrouter-key")
    context = _make_encounter_context()

    response_json = {"choices": [{"message": {"content": "not valid json"}}]}

    with provider._client as client:
        client._transport = _mock_transport(response_json)
        result = provider.normalize(context)

    assert result.status == "error"
    assert len(result.errors) > 0
    assert "OpenRouter clinical normalization failed" in result.errors[0]


def test_openrouter_normalization_missing_api_key():
    """Constructing without an API key raises ProviderError."""
    with patch.object(settings, "OPENROUTER_API_KEY", ""):
        with pytest.raises(ProviderError, match="API key not configured"):
            OpenRouterNormalizationProvider(api_key=None)


def test_openrouter_normalization_timeout():
    """A provider timeout is reported safely without retrying indefinitely."""
    provider = OpenRouterNormalizationProvider(api_key="test-openrouter-key")
    context = _make_encounter_context()
    setattr(settings, "AI_MAX_RETRIES", 0)

    with provider._client as client:
        client._transport = _timeout_transport()
        result = provider.normalize(context)

    assert result.status == "error"
    assert result.errors
    assert "provider timeout" in result.errors[0].lower()


def test_openrouter_normalization_rate_limit():
    """A 429 rate-limit response is categorized as quota exhausted."""
    provider = OpenRouterNormalizationProvider(api_key="test-openrouter-key")
    context = _make_encounter_context()
    setattr(settings, "AI_MAX_RETRIES", 0)

    response_json = {"error": {"message": "Rate limit exceeded"}}
    with provider._client as client:
        client._transport = _mock_transport(response_json, status_code=429)
        result = provider.normalize(context)

    assert result.status == "error"
    assert result.errors
    assert "quota exhausted" in result.errors[0].lower()


def test_openrouter_normalization_server_error():
    """A 5xx server error is categorized as a provider server error."""
    provider = OpenRouterNormalizationProvider(api_key="test-openrouter-key")
    context = _make_encounter_context()
    setattr(settings, "AI_MAX_RETRIES", 0)

    response_json = {"error": {"message": "Internal server error"}}
    with provider._client as client:
        client._transport = _mock_transport(response_json, status_code=500)
        result = provider.normalize(context)

    assert result.status == "error"
    assert result.errors
    assert "provider server error" in result.errors[0].lower()


def test_openrouter_normalization_auth_error():
    """A 401 response is categorized as an authentication error."""
    provider = OpenRouterNormalizationProvider(api_key="test-openrouter-key")
    context = _make_encounter_context()
    setattr(settings, "AI_MAX_RETRIES", 0)

    response_json = {"error": {"message": "Invalid API key"}}
    with provider._client as client:
        client._transport = _mock_transport(response_json, status_code=401)
        result = provider.normalize(context)

    assert result.status == "error"
    assert result.errors
    assert "authentication or permissions" in result.errors[0].lower()


def test_openrouter_normalization_no_text():
    """An empty OpenRouter response is treated as a failure, not fabricated data."""
    provider = OpenRouterNormalizationProvider(api_key="test-openrouter-key")
    context = _make_encounter_context()

    response_json = {"choices": [{"message": {"content": ""}}]}

    with provider._client as client:
        client._transport = _mock_transport(response_json)
        result = provider.normalize(context)

    assert result.status == "error"
    assert result.errors


# ---------------------------------------------------------------------------
# OpenRouter generation provider tests
# ---------------------------------------------------------------------------


def _openrouter_generation_response() -> dict:
    return {
        "choices": [
            {
                "message": {
                    "role": "assistant",
                    "content": json.dumps({
                        "sections": {
                            "patient_and_encounter_details": {
                                "text": "Patient Name: Not documented. Date of Birth: Not documented.",
                                "source_references": [],
                                "missing_information": ["patient name", "date of birth"],
                                "conflicts": [],
                            },
                        },
                        "global_warnings": [],
                        "requires_clinician_review": True,
                    }),
                }
            }
        ],
        "usage": {"prompt_tokens": 150, "completion_tokens": 60, "total_tokens": 210},
    }


def test_openrouter_generation_successful():
    """A successful OpenRouter generation returns a valid GenerationResult."""
    provider = OpenRouterGenerationProvider(api_key="test-openrouter-key")

    norm_data = NormalizedClinicalData(encounter_id=uuid4())
    norm_result = type(
        "MockNormResult",
        (),
        {
            "encounter_id": norm_data.encounter_id,
            "status": "partial",
            "data": norm_data,
            "provider": "mock",
            "model": "mock-v1",
            "warnings": [],
            "errors": [],
        },
    )()

    with provider._client as client:
        client._transport = _mock_transport(_openrouter_generation_response())
        result = provider.generate(norm_result)

    assert result.provider == "openrouter"
    assert result.model == settings.AI_MODEL
    assert result.draft.status == "draft"
    assert result.draft.requires_clinician_review is True
    assert "patient_and_encounter_details" in result.draft.sections
    section = result.draft.sections["patient_and_encounter_details"]
    assert "Not documented" in section.text
    assert "patient name" in section.missing_information
    # Token usage is reported without storing patient content.
    assert result.prompt_tokens == 150
    assert result.completion_tokens == 60
    assert result.total_tokens == 210


def test_openrouter_generation_malformed_json():
    """Malformed JSON from the generation provider raises instead of returning fake draft content."""
    provider = OpenRouterGenerationProvider(api_key="test-openrouter-key")

    norm_data = NormalizedClinicalData(encounter_id=uuid4())
    norm_result = type(
        "MockNormResult",
        (),
        {
            "encounter_id": norm_data.encounter_id,
            "status": "partial",
            "data": norm_data,
            "provider": "mock",
            "model": "mock-v1",
            "warnings": [],
            "errors": [],
        },
    )()

    response_json = {"choices": [{"message": {"content": "broken json"}}]}

    with provider._client as client:
        client._transport = _mock_transport(response_json)
        with pytest.raises(ProviderError, match="summary generation failed"):
            provider.generate(norm_result)


def test_openrouter_generation_missing_api_key():
    """Constructing without an API key raises ProviderError."""
    with patch.object(settings, "OPENROUTER_API_KEY", ""):
        with pytest.raises(ProviderError, match="API key not configured"):
            OpenRouterGenerationProvider(api_key=None)


def test_openrouter_generation_timeout():
    """A generation provider timeout propagates as a ProviderError."""
    provider = OpenRouterGenerationProvider(api_key="test-openrouter-key")

    norm_data = NormalizedClinicalData(encounter_id=uuid4())
    norm_result = type(
        "MockNormResult",
        (),
        {
            "encounter_id": norm_data.encounter_id,
            "status": "partial",
            "data": norm_data,
            "provider": "mock",
            "model": "mock-v1",
            "warnings": [],
            "errors": [],
        },
    )()
    setattr(settings, "AI_MAX_RETRIES", 0)

    with provider._client as client:
        client._transport = _timeout_transport()
        with pytest.raises(ProviderError, match="summary generation failed"):
            provider.generate(norm_result)


def test_openrouter_model_selection_is_configurable():
    """The model used by OpenRouter comes from settings, not a hardcoded string."""
    import inspect

    from app.services.ai.providers_real import OpenRouterNormalizationProvider, OpenRouterGenerationProvider

    # anthropic/claude-3-haiku is not a known OpenRouter model ID (replaced by
    # anthropic/claude-haiku-5.5 at startup to avoid mid-request provider failures),
    # so startup validation substitutes the validated default.
    assert settings.AI_MODEL == "anthropic/claude-haiku-5.5"
    assert "gemini" not in settings.AI_MODEL
    assert "claude-3-sonnet-20240229" not in inspect.getsource(OpenRouterNormalizationProvider.normalize)
    assert "claude-3-sonnet-20240229" not in inspect.getsource(OpenRouterGenerationProvider.generate)


# ---------------------------------------------------------------------------
# Production configuration tests
# ---------------------------------------------------------------------------


def _reset_env() -> None:
    """Reset settings to default values for environment testing."""
    setattr(settings, "APP_ENV", "development")
    setattr(settings, "AI_PROVIDER", "mock")
    setattr(settings, "AI_TRANSCRIPTION_PROVIDER", "mock")
    setattr(settings, "AI_NORMALIZATION_PROVIDER", "mock")
    setattr(settings, "AI_GENERATION_PROVIDER", "mock")
    setattr(settings, "AI_VALIDATION_PROVIDER", "mock")
    setattr(settings, "AI_ENABLE_REAL_PROVIDERS", False)
    setattr(settings, "AI_ANTHROPIC_API_KEY", "")
    setattr(settings, "AI_OPENAI_API_KEY", "")
    setattr(settings, "OPENROUTER_API_KEY", "")


def test_development_uses_mock_without_flag() -> None:
    """Development environment uses mock providers without AI_ENABLE_REAL_PROVIDERS."""
    _reset_env()
    setattr(settings, "APP_ENV", "development")

    svc = get_transcription_service()
    from app.services.ai.mock_transcription_provider import MockTranscriptionProvider

    assert isinstance(svc._provider, MockTranscriptionProvider)


def test_development_uses_mock_with_real_provider_name_and_no_flag() -> None:
    """Development with real provider name but no flag uses mock fallback."""
    _reset_env()
    setattr(settings, "APP_ENV", "development")
    setattr(settings, "AI_TRANSCRIPTION_PROVIDER", "openai")
    # No AI_OPENAI_API_KEY set and no AI_ENABLE_REAL_PROVIDERS

    svc = get_transcription_service()
    from app.services.ai.mock_transcription_provider import MockTranscriptionProvider

    assert isinstance(svc._provider, MockTranscriptionProvider)


def test_test_environment_uses_mock_without_flag() -> None:
    """Test environment uses mock providers without AI_ENABLE_REAL_PROVIDERS."""
    _reset_env()
    setattr(settings, "APP_ENV", "test")
    setattr(settings, "AI_TRANSCRIPTION_PROVIDER", "openai")

    svc = get_transcription_service()
    from app.services.ai.mock_transcription_provider import MockTranscriptionProvider

    assert isinstance(svc._provider, MockTranscriptionProvider)


def test_development_uses_real_provider_with_flag_and_credentials() -> None:
    """Development with AI_ENABLE_REAL_PROVIDERS=True uses real providers."""
    _reset_env()
    setattr(settings, "APP_ENV", "development")
    setattr(settings, "AI_ENABLE_REAL_PROVIDERS", True)
    setattr(settings, "AI_TRANSCRIPTION_PROVIDER", "openai")
    setattr(settings, "AI_OPENAI_API_KEY", "sk-test1234567890abcdef")

    svc = get_transcription_service()
    from app.services.ai.providers_real import OpenAITranscriptionProvider

    assert isinstance(svc._provider, OpenAITranscriptionProvider)


def test_production_uses_mock_by_default() -> None:
    """Production uses mock provider when no real provider is configured."""
    _reset_env()
    setattr(settings, "APP_ENV", "production")
    setattr(settings, "AI_TRANSCRIPTION_PROVIDER", "mock")

    svc = get_transcription_service()
    from app.services.ai.mock_transcription_provider import MockTranscriptionProvider

    assert isinstance(svc._provider, MockTranscriptionProvider)


def test_production_uses_real_provider_with_credentials() -> None:
    """Production uses real provider when configured with credentials."""
    _reset_env()
    setattr(settings, "APP_ENV", "production")
    setattr(settings, "AI_TRANSCRIPTION_PROVIDER", "openai")
    setattr(settings, "AI_OPENAI_API_KEY", "sk-test1234567890abcdef")

    svc = get_transcription_service()
    from app.services.ai.providers_real import OpenAITranscriptionProvider

    assert isinstance(svc._provider, OpenAITranscriptionProvider)


def test_production_missing_credentials_raises_error() -> None:
    """Production with real provider but missing API key raises ValueError."""
    _reset_env()
    setattr(settings, "APP_ENV", "production")
    setattr(settings, "AI_TRANSCRIPTION_PROVIDER", "openai")
    # AI_OPENAI_API_KEY remains ""

    with pytest.raises(ValueError, match="API key.*not set"):
        get_transcription_service()


def test_development_flag_enabled_missing_credentials_raises_error() -> None:
    """Development with AI_ENABLE_REAL_PROVIDERS=True but missing key raises ValueError."""
    _reset_env()
    setattr(settings, "APP_ENV", "development")
    setattr(settings, "AI_ENABLE_REAL_PROVIDERS", True)
    setattr(settings, "AI_TRANSCRIPTION_PROVIDER", "openai")
    # AI_OPENAI_API_KEY remains ""

    with pytest.raises(ValueError, match="API key.*not set"):
        get_transcription_service()


def test_development_error_does_not_expose_api_key() -> None:
    """Error messages must not contain API key values."""
    _reset_env()
    setattr(settings, "APP_ENV", "development")
    setattr(settings, "AI_ENABLE_REAL_PROVIDERS", True)
    setattr(settings, "AI_TRANSCRIPTION_PROVIDER", "openai")
    setattr(settings, "AI_OPENAI_API_KEY", "")

    with pytest.raises(ValueError) as exc_info:
        get_transcription_service()

    error_message = str(exc_info.value)
    assert "sk-" not in error_message
    assert "AI_OPENAI_API_KEY" not in error_message or "API key.*not set" in error_message


def test_independent_provider_selection() -> None:
    """Only explicitly configured providers are enabled; others remain mock."""
    _reset_env()
    setattr(settings, "APP_ENV", "production")
    setattr(settings, "AI_TRANSCRIPTION_PROVIDER", "openai")
    setattr(settings, "AI_OPENAI_API_KEY", "sk-test1234567890abcdef")
    # AI_NORMALIZATION_PROVIDER stays as "mock"

    transcription_service = get_transcription_service()
    from app.services.ai.providers_real import OpenAITranscriptionProvider

    assert isinstance(transcription_service._provider, OpenAITranscriptionProvider)

    normalization_service = get_normalization_service()
    from app.services.ai.mock_transcription_provider import MockTranscriptionProvider
    from app.services.ai.normalization_service import MockNormalizationService

    assert isinstance(normalization_service, MockNormalizationService)


def test_production_openrouter_normalization_with_key() -> None:
    """OpenRouter normalization works with only OPENROUTER_API_KEY."""
    _reset_env()
    setattr(settings, "APP_ENV", "production")
    setattr(settings, "AI_NORMALIZATION_PROVIDER", "openrouter")
    setattr(settings, "OPENROUTER_API_KEY", "sk-or-test-key-1234567890abcdef")
    # AI_ANTHROPIC_API_KEY and AI_OPENAI_API_KEY remain empty

    svc = get_normalization_service()
    from app.services.ai.providers_real import OpenRouterNormalizationProvider

    assert isinstance(svc, OpenRouterNormalizationProvider)


def test_production_openrouter_generation_with_key() -> None:
    """OpenRouter generation works with only OPENROUTER_API_KEY."""
    _reset_env()
    setattr(settings, "APP_ENV", "production")
    setattr(settings, "AI_GENERATION_PROVIDER", "openrouter")
    setattr(settings, "OPENROUTER_API_KEY", "sk-or-test-key-1234567890abcdef")

    svc = get_generation_service()
    from app.services.ai.providers_real import OpenRouterGenerationProvider

    assert isinstance(svc, OpenRouterGenerationProvider)


def test_production_anthropic_without_key_raises() -> None:
    """Anthropic provider without AI_ANTHROPIC_API_KEY raises ValueError."""
    _reset_env()
    setattr(settings, "APP_ENV", "production")
    setattr(settings, "AI_NORMALIZATION_PROVIDER", "anthropic")
    # AI_ANTHROPIC_API_KEY remains ""

    with pytest.raises(ValueError, match="API key is not set"):
        get_normalization_service()


def test_production_openai_without_key_raises() -> None:
    """OpenAI transcription without AI_OPENAI_API_KEY raises ValueError."""
    _reset_env()
    setattr(settings, "APP_ENV", "production")
    setattr(settings, "AI_TRANSCRIPTION_PROVIDER", "openai")
    # AI_OPENAI_API_KEY remains ""

    with pytest.raises(ValueError, match="API key is not set"):
        get_transcription_service()


def test_production_openrouter_without_key_raises() -> None:
    """OpenRouter without OPENROUTER_API_KEY raises ValueError."""
    _reset_env()
    setattr(settings, "APP_ENV", "production")
    setattr(settings, "AI_GENERATION_PROVIDER", "openrouter")
    # OPENROUTER_API_KEY remains ""

    with pytest.raises(ValueError, match="API key is not set"):
        get_generation_service()


def test_development_with_flag_openrouter_with_key() -> None:
    """Development with AI_ENABLE_REAL_PROVIDERS=True and OpenRouter works."""
    _reset_env()
    setattr(settings, "APP_ENV", "development")
    setattr(settings, "AI_ENABLE_REAL_PROVIDERS", True)
    setattr(settings, "AI_GENERATION_PROVIDER", "openrouter")
    setattr(settings, "OPENROUTER_API_KEY", "sk-or-test-key-1234567890abcdef")

    svc = get_generation_service()
    from app.services.ai.providers_real import OpenRouterGenerationProvider

    assert isinstance(svc, OpenRouterGenerationProvider)


def test_development_with_flag_openrouter_without_key_raises() -> None:
    """Development with AI_ENABLE_REAL_PROVIDERS=True but no OpenRouter key raises."""
    _reset_env()
    setattr(settings, "APP_ENV", "development")
    setattr(settings, "AI_ENABLE_REAL_PROVIDERS", True)
    setattr(settings, "AI_GENERATION_PROVIDER", "openrouter")
    # OPENROUTER_API_KEY remains ""

    with pytest.raises(ValueError, match="API key is not set"):
        get_generation_service()


def test_mixed_providers_independent() -> None:
    """Each provider can be independently selected with its own credentials."""
    _reset_env()
    setattr(settings, "APP_ENV", "production")
    setattr(settings, "AI_TRANSCRIPTION_PROVIDER", "openai")
    setattr(settings, "AI_OPENAI_API_KEY", "sk-openai-test1234567890abcdef")
    setattr(settings, "AI_NORMALIZATION_PROVIDER", "openrouter")
    setattr(settings, "OPENROUTER_API_KEY", "sk-or-test-google-1234567890abcdef")
    # AI_GENERATION_PROVIDER stays "mock"

    transcription_service = get_transcription_service()
    from app.services.ai.providers_real import OpenAITranscriptionProvider

    assert isinstance(transcription_service._provider, OpenAITranscriptionProvider)

    normalization_service = get_normalization_service()
    from app.services.ai.providers_real import OpenRouterNormalizationProvider

    assert isinstance(normalization_service, OpenRouterNormalizationProvider)

    generation_service = get_generation_service()
    from app.services.ai.generation_service import GenerationService

    assert isinstance(generation_service, GenerationService)


# ---------------------------------------------------------------------------
# Provider error handling and configuration validation tests
# ---------------------------------------------------------------------------


def test_real_provider_missing_key_raises_instead_of_mock_fallback() -> None:
    """Real provider mode with missing credentials must raise, not fall back to mock."""
    original_env = {
        "AI_ENABLE_REAL_PROVIDERS": settings.AI_ENABLE_REAL_PROVIDERS,
        "AI_GENERATION_PROVIDER": settings.AI_GENERATION_PROVIDER,
        "OPENROUTER_API_KEY": settings.OPENROUTER_API_KEY,
    }
    try:
        setattr(settings, "AI_ENABLE_REAL_PROVIDERS", True)
        setattr(settings, "AI_GENERATION_PROVIDER", "openrouter")
        setattr(settings, "OPENROUTER_API_KEY", "")
        try:
            get_generation_service()
            assert False, "Expected ValueError for missing API key in real provider mode"
        except ValueError as exc:
            assert "API key" in str(exc)
            assert "OPENROUTER_API_KEY" not in str(exc)
    finally:
        for key, value in original_env.items():
            setattr(settings, key, value)


# ---------------------------------------------------------------------------
# Error category and provider error handling tests
# ---------------------------------------------------------------------------


def test_error_category_quota_exhausted() -> None:
    """_error_category must classify 429 RESOURCE_EXHAUSTED as quota exhausted."""
    from app.services.ai.providers_real import _error_category

    category = _error_category(429, "You exceeded your current quota")
    assert category == "quota exhausted"

    category = _error_category(None, "RESOURCE_EXHAUSTED. quota exceeded")
    assert category == "quota exhausted"


def test_error_category_auth_failure() -> None:
    """_error_category must classify 401/403 as authentication or permissions."""
    from app.services.ai.providers_real import _error_category

    category = _error_category(401, "API key not valid")
    assert category == "authentication or permissions"

    category = _error_category(403, "insufficient permissions")
    assert category == "authentication or permissions"


def test_error_category_model_not_found() -> None:
    """_error_category must classify 404 as model not found or unavailable."""
    from app.services.ai.providers_real import _error_category

    category = _error_category(404, "model not found")
    assert category == "model not found or unavailable"

    category = _error_category(None, "invalid model name")
    assert category == "model not found or unavailable"


def test_error_category_timeout() -> None:
    """_error_category must classify timeouts as provider timeout."""
    from app.services.ai.providers_real import _error_category

    category = _error_category(408, "request timeout")
    assert category == "provider timeout"

    category = _error_category(504, "gateway timeout")
    assert category == "provider timeout"

    category = _error_category(None, "deadline exceeded")
    assert category == "provider timeout"


def test_error_category_server_error() -> None:
    """_error_category must classify 5xx as provider server error."""
    from app.services.ai.providers_real import _error_category

    category = _error_category(500, "internal server error")
    assert category == "provider server error"

    category = _error_category(503, "service unavailable")
    assert category == "provider server error"


def test_error_category_client_error() -> None:
    """_error_category must classify other 4xx as client error."""
    from app.services.ai.providers_real import _error_category

    category = _error_category(400, "bad request")
    assert category == "client error"


def test_error_category_network() -> None:
    """_error_category must classify network errors as network/connectivity."""
    from app.services.ai.providers_real import _error_category

    category = _error_category(None, "network connection failed")
    assert category == "network/connectivity"

    category = _error_category(None, "DNS resolution failed")
    assert category == "network/connectivity"


def test_error_category_unknown() -> None:
    """_error_category must return 'provider error' for unrecognized errors."""
    from app.services.ai.providers_real import _error_category

    category = _error_category(None, "something went wrong")
    assert category == "provider error"


def test_openrouter_normalization_quota_error_preserved() -> None:
    """OpenRouterNormalizationProvider must preserve 429 quota error without leaking secrets."""
    provider = OpenRouterNormalizationProvider(api_key="sk-or-secret-test-key-12345")
    context = _make_encounter_context()
    setattr(settings, "AI_MAX_RETRIES", 0)
    with provider._client as client:
        client._transport = _mock_transport({"error": {"message": "Rate limit exceeded"}}, status_code=429)
        result = provider.normalize(context)

    assert result.status == "error"
    assert result.errors
    assert "quota exhausted" in result.errors[0].lower()
    assert "sk-or-secret-test-key-12345" not in str(result.errors)


def test_openrouter_normalization_auth_error_preserved() -> None:
    """OpenRouterNormalizationProvider must preserve 401 auth error without leaking secrets."""
    provider = OpenRouterNormalizationProvider(api_key="sk-or-secret-test-key-12345")
    context = _make_encounter_context()
    setattr(settings, "AI_MAX_RETRIES", 0)
    with provider._client as client:
        client._transport = _mock_transport({"error": {"message": "Invalid API key"}}, status_code=401)
        result = provider.normalize(context)

    assert result.status == "error"
    assert result.errors
    assert "authentication or permissions" in result.errors[0].lower()
    assert "sk-or-secret-test-key-12345" not in str(result.errors)


def test_openrouter_normalization_unexpected_error() -> None:
    """OpenRouterNormalizationProvider must handle unexpected exceptions gracefully."""
    provider = OpenRouterNormalizationProvider(api_key="test-openrouter-key")
    context = _make_encounter_context()
    setattr(settings, "AI_MAX_RETRIES", 0)

    def handler(request: httpx.Request) -> httpx.Response:
        raise RuntimeError("boom")

    with provider._client as client:
        client._transport = httpx.MockTransport(handler)
        result = provider.normalize(context)

    assert result.status == "error"
    assert result.errors
    assert "unexpected error" in result.errors[0].lower()


def test_is_permanent_failure_provider_errors() -> None:
    """_is_permanent_failure must return True for provider errors (quota, auth, model)."""
    from app.services.ai.pipeline import PipelineResult, _is_permanent_failure

    # Quota exhausted
    result = PipelineResult(encounter_id="00000000-0000-0000-0000-000000000001")
    result.status = "error"
    result.errors = ["OpenRouter clinical normalization failed: quota exhausted (rate limit exceeded)"]
    assert _is_permanent_failure(result) is True

    # Authentication failure
    result = PipelineResult(encounter_id="00000000-0000-0000-0000-000000000001")
    result.status = "error"
    result.errors = ["OpenRouter clinical normalization failed: authentication or permissions (invalid API key)"]
    assert _is_permanent_failure(result) is True

    # Model not found
    result = PipelineResult(encounter_id="00000000-0000-0000-0000-000000000001")
    result.status = "error"
    result.errors = ["OpenRouter summary generation failed: model not found or unavailable (model not found)"]
    assert _is_permanent_failure(result) is True

    # Non-permanent error (no provider keywords)
    result = PipelineResult(encounter_id="00000000-0000-0000-0000-000000000001")
    result.status = "error"
    result.errors = ["Document extraction failed: storage read unavailable"]
    assert _is_permanent_failure(result) is False

    # No errors at all
    result = PipelineResult(encounter_id="00000000-0000-0000-0000-000000000001")
    result.errors = []
    assert _is_permanent_failure(result) is False
