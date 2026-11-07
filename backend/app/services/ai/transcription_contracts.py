from __future__ import annotations

from typing import Literal
from uuid import UUID
from pydantic import BaseModel, ConfigDict, Field


class TranscriptionSegment(BaseModel):
    """A single timestamped segment of transcribed audio."""

    model_config = ConfigDict(extra="forbid")
    start_time: float = Field(ge=0, description="Start time in seconds from the beginning of the audio")
    end_time: float = Field(ge=0, description="End time in seconds from the beginning of the audio")
    text: str = Field(..., description="Transcribed text for this segment")
    confidence: float | None = Field(
        default=None, ge=0, le=100, description="Confidence score (0-100) for this segment, if available"
    )

    def model_post_init(self, __context):
        if self.end_time < self.start_time:
            raise ValueError("end_time must be >= start_time")


class ProviderTranscriptionResult(BaseModel):
    """Result returned by an audio transcription provider.

    Does not include upload metadata (upload_id, filename) — that is added
    by the transcription service layer.
    """

    model_config = ConfigDict(extra="forbid")
    text: str = Field(..., description="Full transcribed text")
    language: str | None = Field(
        default=None, description="Detected or specified language code (e.g. 'en', 'es')"
    )
    segments: list[TranscriptionSegment] = Field(
        default_factory=list, description="Timestamped segments, if the provider supports them"
    )
    duration_seconds: float | None = Field(
        default=None, ge=0, description="Audio duration in seconds, if available"
    )
    confidence: float | None = Field(
        default=None, ge=0, le=100, description="Overall confidence score (0-100), if available"
    )
    warnings: list[str] = Field(default_factory=list, description="Non-fatal provider warnings")
    errors: list[str] = Field(default_factory=list, description="Non-fatal provider errors")
    provider: str = Field(..., description="Provider name (e.g. 'mock', 'whisper', 'google')")
    model: str | None = Field(default=None, description="Model identifier used by the provider")


class TranscriptionResult(BaseModel):
    """Final transcription result returned by the transcription service.

    Includes upload metadata so it can later integrate with EncounterContext
    and SourceArtifact without duplicating information.
    """

    model_config = ConfigDict(extra="forbid")
    upload_id: UUID
    filename: str
    content_type: str
    status: Literal["success", "empty", "unsupported", "error", "timeout"]
    text: str = Field(default="", description="Full transcribed text")
    language: str | None = Field(default=None, description="Detected or specified language code")
    segments: list[TranscriptionSegment] = Field(default_factory=list)
    duration_seconds: float | None = Field(default=None, ge=0)
    confidence: float | None = Field(default=None, ge=0, le=100)
    provider: str
    model: str | None = None
    warnings: list[str] = Field(default_factory=list)
    errors: list[str] = Field(default_factory=list)
