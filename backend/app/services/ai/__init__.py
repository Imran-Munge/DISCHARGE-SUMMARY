"""Provider-agnostic, safety-oriented AI discharge-summary foundation."""
from app.services.ai.contracts import EncounterContext, GenerationResult, SourceArtifact, StructuredDischargeDraft
from app.services.ai.providers import AudioTranscriptionProvider, DischargeSummaryProvider, MockDischargeSummaryProvider

__all__ = ["EncounterContext", "GenerationResult", "SourceArtifact", "StructuredDischargeDraft", "AudioTranscriptionProvider", "DischargeSummaryProvider", "MockDischargeSummaryProvider"]
