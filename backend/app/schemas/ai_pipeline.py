from datetime import datetime
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field


class ValidationIssueResponse(BaseModel):
    """A validation issue returned to the API caller."""

    model_config = ConfigDict(extra="forbid")
    severity: Literal["info", "warning", "error", "critical"]
    field: str
    description: str
    source_references: list[str] = Field(default_factory=list)
    section: str | None = None


class DraftSectionResponse(BaseModel):
    """A single generated draft section."""

    model_config = ConfigDict(extra="forbid")
    text: str
    source_references: list[str] = Field(default_factory=list)
    missing_information: list[str] = Field(default_factory=list)
    conflicts: list[str] = Field(default_factory=list)


class DraftResponse(BaseModel):
    """Generated draft summary. Always remains a draft awaiting clinician review."""

    model_config = ConfigDict(extra="forbid")
    status: Literal["draft"] = "draft"
    sections: dict[str, DraftSectionResponse] = Field(default_factory=dict)
    requires_clinician_review: Literal[True] = True


class PipelineResponse(BaseModel):
    """Structured response from the AI discharge-summary pipeline."""

    model_config = ConfigDict(extra="forbid")
    encounter_id: UUID
    status: Literal["success", "partial", "empty", "error"]
    draft: DraftResponse | None = None
    validation_issues: list[ValidationIssueResponse] = Field(default_factory=list)
    validation_can_proceed_to_review: bool = False
    warnings: list[str] = Field(default_factory=list)
    errors: list[str] = Field(default_factory=list)
    stage_statuses: dict[str, str] = Field(default_factory=dict)
    provider_modes: dict[str, str] = Field(default_factory=dict)


def map_pipeline_result(result) -> PipelineResponse:
    """Map an internal PipelineResult to the public API response schema."""
    def provider_name(value) -> str | None:
        name = getattr(value, "provider", None)
        return name if isinstance(name, str) and name else None

    draft_response = None
    if result.generation_result is not None:
        draft = result.generation_result.draft
        draft_response = DraftResponse(
            status="draft",
            sections={
                key: DraftSectionResponse(
                    text=section.text,
                    source_references=list(section.source_references),
                    missing_information=list(section.missing_information),
                    conflicts=list(section.conflicts),
                )
                for key, section in draft.sections.items()
            },
            requires_clinician_review=draft.requires_clinician_review,
        )

    validation_issues = []
    validation_can_proceed = False
    if result.validation_result is not None:
        validation_issues = [
            ValidationIssueResponse(
                severity=issue.severity,
                field=issue.field,
                description=issue.description,
                source_references=list(issue.source_references),
                section=issue.section,
            )
            for issue in result.validation_result.issues
        ]
        validation_can_proceed = result.validation_result.can_proceed_to_review

    return PipelineResponse(
        encounter_id=result.encounter_id,
        status=result.status,
        draft=draft_response,
        validation_issues=validation_issues,
        validation_can_proceed_to_review=validation_can_proceed,
        warnings=list(result.warnings),
        errors=list(result.errors),
        stage_statuses=dict(result.stage_statuses),
        provider_modes={key: name for key, name in (
            ("normalization", provider_name(result.normalization_result)),
            ("generation", provider_name(result.generation_result)),
            ("transcription", next(iter(result.transcription_providers), None)
             if isinstance(result.transcription_providers, list) else None),
        ) if name is not None},
    )
