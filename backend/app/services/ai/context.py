from __future__ import annotations
from uuid import UUID
from sqlalchemy import select
from sqlalchemy.orm import Session
from app.models import DischargeSummary, Encounter, UploadObject
from app.services.ai.contracts import EncounterContext, SourceArtifact

DOCUMENT_PREFIXES = (
    "application/pdf",
    "application/vnd.openxmlformats-officedocument",
    "application/msword",
)
AUDIO_PREFIX = "audio/"

def _artifact_kind(content_type: str) -> str | None:
    normalized = (content_type or "").lower()
    if normalized.startswith(AUDIO_PREFIX):
        return "audio"
    if normalized.startswith(DOCUMENT_PREFIXES):
        return "document"
    return None

def build_encounter_context(db: Session, *, tenant_id: UUID, encounter_id: UUID) -> EncounterContext:
    """Metadata-only context; tenant and encounter scope are mandatory.

    Only clean uploads are included. Private file reads, extraction, OCR and
    transcription are separate pipeline stages.
    """
    encounter = db.scalar(select(Encounter).where(
        Encounter.id == encounter_id, Encounter.tenant_id == tenant_id
    ))
    if encounter is None:
        raise LookupError("Encounter not found")

    summary = db.scalar(select(DischargeSummary).where(
        DischargeSummary.encounter_id == encounter.id,
        DischargeSummary.tenant_id == tenant_id,
    ))
    uploads = db.scalars(select(UploadObject).where(
        UploadObject.encounter_id == encounter.id,
        UploadObject.tenant_id == tenant_id,
        UploadObject.status == "clean",
    ).order_by(UploadObject.created_at.asc())).all()

    artifacts = []
    warnings = []
    for upload in uploads:
        kind = _artifact_kind(upload.content_type)
        if kind is None:
            warnings.append(f"Unsupported artifact type excluded: {upload.id}")
            continue
        artifacts.append(SourceArtifact(
            upload_id=upload.id,
            kind=kind,
            filename=upload.original_filename or "Uploaded file",
            content_type=upload.content_type,
            status=upload.status,
            source_reference=f"upload:{upload.id}",
        ))
    if not artifacts:
        warnings.append("No clean, supported encounter artifacts are available.")

    return EncounterContext(
        tenant_id=tenant_id, encounter_id=encounter.id, patient_id=encounter.patient_id,
        encounter_number=encounter.encounter_number,
        template_type=summary.template_type if summary else "standard",
        clinical_notes=summary.clinical_notes if summary else None,
        artifacts=artifacts, warnings=warnings,
    )
