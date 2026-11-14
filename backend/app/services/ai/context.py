from __future__ import annotations
from uuid import UUID
from sqlalchemy import select
from sqlalchemy.orm import Session
from app.core.config import settings
from app.models import DischargeSummary, Encounter, UploadObject
from app.services.ai.contracts import EncounterContext, SourceArtifact
from app.services.ai.transcription_contracts import TranscriptionResult
from app.services.ai.transcription_service import TranscriptionService
from app.services.cloudinary_upload_storage import CloudinaryUploadStorage
from app.services.storage import StorageUnavailable

DOCUMENT_PREFIXES = (
    "application/pdf",
    "application/vnd.openxmlformats-officedocument",
    "application/msword",
    "image/",
)
AUDIO_PREFIX = "audio/"

def _artifact_kind(content_type: str) -> str | None:
    normalized = (content_type or "").lower()
    if normalized.startswith(AUDIO_PREFIX):
        return "audio"
    if normalized.startswith(DOCUMENT_PREFIXES):
        return "document"
    return None

def build_encounter_context(
    db: Session, *, tenant_id: UUID, encounter_id: UUID,
    transcription_service: TranscriptionService | None = None,
) -> EncounterContext:
    """Metadata-only context; tenant and encounter scope are mandatory.

    Uploads eligible under the configured scanning policy are included.
    With scanning disabled, `ready` uploads and legacy quarantined uploads
    are eligible because upload completion already enforced signature, size,
    checksum and authenticated-storage validation. A scan result is never
    fabricated, and no scan-job state is consulted.
    Clean uploads from a previously enabled scanner remain eligible. Audio
    uploads are optionally
    transcribed via the injected TranscriptionService; transcription results
    are appended to EncounterContext.transcripts. Private file reads,
    extraction, OCR are separate pipeline stages.

    Args:
        db: SQLAlchemy session.
        tenant_id: Tenant scope (mandatory).
        encounter_id: Encounter scope (mandatory).
        transcription_service: Optional transcription service for audio
            uploads. When None, audio uploads are still listed as artifacts
            but are not transcribed.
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
    ).order_by(UploadObject.created_at.asc())).all()
    eligible_uploads = []
    for upload in uploads:
        if upload.status in ("ready", "clean"):
            eligible_uploads.append(upload)
        elif not settings.MALWARE_SCANNING_ENABLED and upload.status == "quarantined":
            eligible_uploads.append(upload)

    # Validate that eligible uploads have a valid Cloudinary storage key.
    # A key starting with "pending/" indicates the upload lifecycle is incomplete
    # (content not yet persisted or completion step was not reached).
    # An empty or missing storage key similarly prevents Cloudinary retrieval.
    for upload in eligible_uploads:
        if not upload.storage_key:
            raise ValueError(
                f"Upload {upload.id} has a missing storage key. "
                "The upload lifecycle may not be complete. Please retry the upload."
            )
        if upload.storage_key.startswith("pending/"):
            raise ValueError(
                f"Upload {upload.id} has an incomplete storage key. "
                "Please retry the upload or wait for validation to finish."
            )

    artifacts = []
    transcripts = []
    transcript_sources: dict[UUID, str] = {}
    transcription_results: dict[UUID, TranscriptionResult] = {}
    warnings = []
    storage = None
    storage_unavailable = False

    for upload in eligible_uploads:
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
            storage_key=upload.storage_key,
        ))

        # Transcribe clean audio uploads when a transcription service is provided.
        if kind == "audio" and transcription_service is not None and not storage_unavailable:
            if storage is None:
                try:
                    storage = CloudinaryUploadStorage()
                except StorageUnavailable:
                    storage_unavailable = True
                    warnings.append("Audio transcription unavailable: storage is not configured.")
                    continue
                except Exception:
                    storage_unavailable = True
                    warnings.append("Audio transcription unavailable: storage initialization failed.")
                    continue
            try:
                body = storage.read_private_object(upload.storage_key, upload.content_type)
            except StorageUnavailable:
                warnings.append(f"Audio transcription skipped for upload {upload.id}: storage read unavailable.")
                continue
            except Exception:
                warnings.append(f"Audio transcription skipped for upload {upload.id}: unable to read audio.")
                continue

            result = transcription_service.transcribe(
                upload_id=upload.id,
                filename=upload.original_filename or "Uploaded file",
                content_type=upload.content_type,
                body=body,
            )

            if result.status == "success" and result.text.strip():
                transcripts.append(result.text)
                transcript_sources[upload.id] = result.text
                transcription_results[upload.id] = result
                if result.warnings:
                    warnings.extend(result.warnings)
            else:
                if result.errors:
                    warnings.extend(result.errors)
                if result.warnings:
                    warnings.extend(result.warnings)

    if not artifacts:
        warnings.append("No clean, supported encounter artifacts are available.")

    return EncounterContext(
        tenant_id=tenant_id, encounter_id=encounter.id, patient_id=encounter.patient_id,
        encounter_number=encounter.encounter_number,
        template_type=summary.template_type if summary else "standard",
        clinical_notes=summary.clinical_notes if summary else None,
        artifacts=artifacts, transcripts=transcripts,
        transcript_sources=transcript_sources,
        transcription_results=transcription_results, warnings=warnings,
    )
