from __future__ import annotations
from abc import ABC, abstractmethod
from app.services.ai.contracts import EncounterContext, GenerationResult, StructuredDischargeDraft

class AudioTranscriptionProvider(ABC):
    """Future audio-to-text boundary; implementation must document privacy/retention."""
    @abstractmethod
    def transcribe(self, audio_bytes: bytes, content_type: str) -> str:
        raise NotImplementedError

class DischargeSummaryProvider(ABC):
    """Provider boundary for structured draft generation."""
    @abstractmethod
    def generate(self, context: EncounterContext) -> GenerationResult:
        raise NotImplementedError

class MockDischargeSummaryProvider(DischargeSummaryProvider):
    """No network calls and no clinical content; safe for wiring/tests."""
    def generate(self, context: EncounterContext) -> GenerationResult:
        draft = StructuredDischargeDraft(
            status="mock",
            global_warnings=[
                "Mock provider only: no clinical summary was generated.",
                "A configured, approved AI provider and clinician review are required.",
            ],
        )
        return GenerationResult(
            provider="mock", model="no-model", draft=draft,
            input_artifact_ids=[item.upload_id for item in context.artifacts],
        )
