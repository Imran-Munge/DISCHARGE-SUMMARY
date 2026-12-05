"""Persistence layer for AI document extraction and audio transcription results.

All functions accept a tenant-scoped SQLAlchemy session and write rows that
are protected by PostgreSQL Row Level Security (RLS). The session's tenant
context (myapp.tenant_id / myapp.user_id) must already be established by the
calling dependency (e.g. get_tenant_db) before these functions are invoked.

Each persistence operation runs inside its own savepoint (db.begin_nested()),
so a failure in one source does not poison the outer session or block other
sources. No processing-job lifecycle or retry logic is implemented here; that
is Phase 4.4.
"""

from __future__ import annotations

import logging
from datetime import datetime, timezone
from typing import Optional
from uuid import UUID, uuid4

from sqlalchemy import select

logger = logging.getLogger(__name__)
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.models.identity import (
    AudioTranscription,
    DocumentExtraction,
    Encounter,
    ExtractionPage,
    GenerationRun,
    DraftSection,
    DraftVersion,
    NormalizationRun,
    ProcessingJob,
    TranscriptionSegment,
    UploadObject,
    ValidationIssue,
    ValidationResult,
)
from app.services.ai.contracts import SourceArtifact
from app.services.ai.extraction_contracts import (
    DocumentExtractionResult,
    PageExtraction,
)
from app.services.ai.normalization_contracts import NormalizationResult
from app.services.ai.ocr_contracts import OcrWord
from app.services.ai.transcription_contracts import (
    TranscriptionResult,
    TranscriptionSegment as TranscriptionSegmentContract,
)
from app.services.ai.validation_contracts import ValidationResult as ValidationResultContract
from app.services.audit import record_event
from app.core.config import settings


def _get_upload(
    db: Session, *, tenant_id: UUID, upload_id: UUID
) -> Optional[UploadObject]:
    """Fetch an upload, verifying tenant scope and that it is ready for extraction.

    Accepts uploads with status "clean" (fully processed), "ready" (validation
    passed, malware scanning disabled), and "quarantined" ONLY when malware
    scanning is disabled. When scanning is enabled, quarantined uploads are
    not yet safe for AI extraction.
    """
    statuses = ["clean", "ready", "policy_exempt"]
    if not settings.MALWARE_SCANNING_ENABLED:
        statuses.append("quarantined")
    return db.scalar(
        select(UploadObject).where(
            UploadObject.id == upload_id,
            UploadObject.tenant_id == tenant_id,
            UploadObject.status.in_(tuple(statuses)),
        )
    )


def _get_encounter(
    db: Session, *, tenant_id: UUID, encounter_id: UUID
) -> Optional[Encounter]:
    """Fetch an encounter, verifying tenant scope."""
    return db.scalar(
        select(Encounter).where(
            Encounter.id == encounter_id, Encounter.tenant_id == tenant_id
        )
    )


def _find_existing_extraction(
    db: Session, *, tenant_id: UUID, upload_id: UUID
) -> Optional[DocumentExtraction]:
    """Find an existing DocumentExtraction for this upload and tenant (idempotency lookup)."""
    return db.scalar(
        select(DocumentExtraction).where(
            DocumentExtraction.upload_id == upload_id,
            DocumentExtraction.tenant_id == tenant_id,
        )
    )


def _find_existing_transcription(
    db: Session, *, tenant_id: UUID, upload_id: UUID
) -> Optional[AudioTranscription]:
    """Find an existing AudioTranscription for this upload and tenant (idempotency lookup)."""
    return db.scalar(
        select(AudioTranscription).where(
            AudioTranscription.upload_id == upload_id,
            AudioTranscription.tenant_id == tenant_id,
        )
    )


def save_document_extraction(
    db: Session,
    *,
    tenant_id: UUID,
    encounter_id: UUID,
    artifact: SourceArtifact,
    result: DocumentExtractionResult,
) -> DocumentExtraction:
    """Persist a document extraction result and its pages atomically.

    Runs inside a savepoint so a child-record failure rolls back only this
    source's changes, leaving the outer session and other sources usable.

    Idempotent: if a DocumentExtraction already exists for this upload and
    tenant, its rows are updated in place rather than duplicated.

    Verifies the upload exists, belongs to the tenant, and is clean.
    Child ExtractionPage rows are created in the same savepoint.
    On any failure, the savepoint is rolled back and the exception
    propagates to the caller.
    """
    upload = _get_upload(db, tenant_id=tenant_id, upload_id=artifact.upload_id)
    if upload is None:
        raise ValueError(
            f"Upload {artifact.upload_id} not found, not clean, or not in tenant {tenant_id}"
        )

    encounter = _get_encounter(db, tenant_id=tenant_id, encounter_id=encounter_id)
    if encounter is None:
        raise ValueError(
            f"Encounter {encounter_id} not found or not in tenant {tenant_id}"
        )

    with db.begin_nested():
        existing = _find_existing_extraction(
            db, tenant_id=tenant_id, upload_id=artifact.upload_id
        )
        if existing is not None:
            extraction = existing
            extraction.filename = result.filename
            extraction.content_type = result.content_type
            extraction.status = result.status
            extraction.page_count = result.page_count
            extraction.full_text = result.full_text or None
            extraction.warnings = list(result.warnings) if result.warnings else None
            extraction.errors = list(result.errors) if result.errors else None
            extraction.ocr_applied_pages = (
                [p.page_number for p in result.pages if p.ocr_applied] or None
            )
            # Remove existing child pages to avoid duplicates on retry
            db.query(type(extraction.pages[0]) if extraction.pages else ExtractionPage).filter(
                ExtractionPage.extraction_id == extraction.id
            ).delete(synchronize_session=False)
            db.flush()
        else:
            extraction = DocumentExtraction(
                tenant_id=tenant_id,
                upload_id=artifact.upload_id,
                filename=result.filename,
                content_type=result.content_type,
                status=result.status,
                page_count=result.page_count,
                full_text=result.full_text or None,
                warnings=list(result.warnings) if result.warnings else None,
                errors=list(result.errors) if result.errors else None,
                ocr_applied_pages=(
                    [p.page_number for p in result.pages if p.ocr_applied] or None
                ),
            )
            db.add(extraction)
            db.flush()  # Assign extraction.id before inserting child pages

        for page in result.pages:
            db.add(
                ExtractionPage(
                    extraction_id=extraction.id,
                    page_number=page.page_number,
                    text=page.text,
                    source_reference=page.source_reference,
                    ocr_applied=page.ocr_applied,
                    ocr_words=(
                        [w.model_dump(mode="json") for w in page.ocr_words]
                        if page.ocr_words
                        else None
                    ),
                )
            )

    return extraction


def save_audio_transcription(
    db: Session,
    *,
    tenant_id: UUID,
    encounter_id: UUID,
    result: TranscriptionResult,
) -> AudioTranscription:
    """Persist an audio transcription result and its segments atomically.

    Runs inside a savepoint so a child-record failure rolls back only this
    source's changes, leaving the outer session and other sources usable.

    Idempotent: if an AudioTranscription already exists for this upload and
    tenant, its rows are updated in place rather than duplicated.

    Verifies the upload exists, belongs to the tenant, and is clean.
    Child TranscriptionSegment rows are created in the same savepoint.
    On any failure, the savepoint is rolled back and the exception
    propagates to the caller.
    """
    upload = _get_upload(db, tenant_id=tenant_id, upload_id=result.upload_id)
    if upload is None:
        raise ValueError(
            f"Upload {result.upload_id} not found, not clean, or not in tenant {tenant_id}"
        )

    encounter = _get_encounter(db, tenant_id=tenant_id, encounter_id=encounter_id)
    if encounter is None:
        raise ValueError(
            f"Encounter {encounter_id} not found or not in tenant {tenant_id}"
        )

    with db.begin_nested():
        existing = _find_existing_transcription(
            db, tenant_id=tenant_id, upload_id=result.upload_id
        )
        if existing is not None:
            transcription = existing
            transcription.filename = result.filename
            transcription.content_type = result.content_type
            transcription.status = result.status
            transcription.text = result.text
            transcription.language = result.language
            transcription.duration_seconds = result.duration_seconds
            transcription.confidence = result.confidence
            transcription.provider = result.provider
            transcription.model = result.model
            transcription.warnings = list(result.warnings) if result.warnings else None
            transcription.errors = list(result.errors) if result.errors else None
            # Remove existing child segments to avoid duplicates on retry
            db.query(TranscriptionSegment).filter(
                TranscriptionSegment.transcription_id == transcription.id
            ).delete(synchronize_session=False)
            db.flush()
        else:
            transcription = AudioTranscription(
                tenant_id=tenant_id,
                upload_id=result.upload_id,
                filename=result.filename,
                content_type=result.content_type,
                status=result.status,
                text=result.text,
                language=result.language,
                duration_seconds=result.duration_seconds,
                confidence=result.confidence,
                provider=result.provider,
                model=result.model,
                warnings=list(result.warnings) if result.warnings else None,
                errors=list(result.errors) if result.errors else None,
            )
            db.add(transcription)
            db.flush()  # Assign transcription.id before inserting child segments

        for segment in result.segments:
            db.add(
                TranscriptionSegment(
                    transcription_id=transcription.id,
                    start_time=segment.start_time,
                    end_time=segment.end_time,
                    text=segment.text,
                    confidence=segment.confidence,
                )
            )

    return transcription


# ---------------------------------------------------------------------------
# Normalization persistence
# ---------------------------------------------------------------------------


def _json_safe(obj):
    """Recursively convert UUIDs and other non-JSON-serializable types to strings."""
    if isinstance(obj, UUID):
        return str(obj)
    if isinstance(obj, dict):
        return {k: _json_safe(v) for k, v in obj.items()}
    if isinstance(obj, list):
        return [_json_safe(v) for v in obj]
    return obj


def save_normalization_run(
    db: Session,
    *,
    tenant_id: UUID,
    encounter_id: UUID,
    result: NormalizationResult,
    execution_id: UUID | None = None,
) -> NormalizationRun:
    """Persist a normalization result atomically.

    Runs inside a savepoint so a failure rolls back only this operation.

    Each genuinely new processing attempt creates a new NormalizationRun.
    Previous normalization results are preserved and never overwritten.

    Verifies the encounter exists and belongs to the tenant.

    execution_id correlates this run with a specific processing execution.
    When None (direct callers without a job), the run is uncorrelated.
    """
    encounter = _get_encounter(db, tenant_id=tenant_id, encounter_id=encounter_id)
    if encounter is None:
        raise ValueError(
            f"Encounter {encounter_id} not found or not in tenant {tenant_id}"
        )

    with db.begin_nested():
        run = NormalizationRun(
            tenant_id=tenant_id,
            encounter_id=encounter_id,
            provider=result.provider,
            model=result.model or "",
            status=result.status,
            normalized_data=_json_safe(
                result.data.model_dump() if result.data is not None else None
            ),
            missing_fields=(
                list(result.data.missing_fields)
                if result.data and result.data.missing_fields
                else None
            ),
            conflicting_fields=(
                list(result.data.conflicting_fields)
                if result.data and result.data.conflicting_fields
                else None
            ),
            source_references=(
                list(result.data.source_references)
                if result.data and result.data.source_references
                else None
            ),
            warnings=list(result.warnings) if result.warnings else None,
            errors=list(result.errors) if result.errors else None,
            execution_id=execution_id,
        )
        db.add(run)
        db.flush()

    return run


# ---------------------------------------------------------------------------
# Generation + draft section persistence
# ---------------------------------------------------------------------------


def save_generation_run(
    db: Session,
    *,
    tenant_id: UUID,
    encounter_id: UUID,
    result: GenerationResult,
    execution_id: UUID | None = None,
) -> GenerationRun:
    """Persist a generation result and its draft sections atomically.

    Runs inside a savepoint so a failure rolls back only this operation.

    Each genuinely new generation attempt creates a new GenerationRun.
    Previous generation records and their DraftSection children are preserved
    and never overwritten.

    Verifies the encounter exists and belongs to the tenant.
    All draft sections are written with the existing section keys.

    execution_id correlates this run with a specific processing execution.
    When None (direct callers without a job), the run is uncorrelated.
    """
    encounter = _get_encounter(db, tenant_id=tenant_id, encounter_id=encounter_id)
    if encounter is None:
        raise ValueError(
            f"Encounter {encounter_id} not found or not in tenant {tenant_id}"
        )

    with db.begin_nested():
        run = GenerationRun(
            tenant_id=tenant_id,
            encounter_id=encounter_id,
            provider=result.provider,
            model=result.model or "",
            status="success",  # Generation completed successfully (draft content)
            draft_sections=(
                {k: v.model_dump(mode="json") for k, v in result.draft.sections.items()}
                if result.draft.sections
                else None
            ),
            global_warnings=list(result.draft.global_warnings) if result.draft.global_warnings else None,
            input_artifact_ids=_json_safe(list(result.input_artifact_ids)) if result.input_artifact_ids else None,
            execution_id=execution_id,
        )
        db.add(run)
        db.flush()

        for section_key, section in result.draft.sections.items():
            db.add(
                DraftSection(
                    generation_id=run.id,
                    section_key=section_key,
                    text=section.text,
                    source_references=list(section.source_references),
                    missing_information=list(section.missing_information),
                    conflicts=list(section.conflicts),
                )
            )

    return run


# ---------------------------------------------------------------------------
# Validation + validation issue persistence
# ---------------------------------------------------------------------------


def save_validation_result(
    db: Session,
    *,
    tenant_id: UUID,
    encounter_id: UUID,
    generation_run_id: UUID | None,
    result: ValidationResultContract,
) -> ValidationResult:
    """Persist a validation result and its issues atomically.

    Runs inside a savepoint so a failure rolls back only this operation.

    Idempotent: if a ValidationResult already exists for this encounter and
    tenant, its rows are updated in place rather than duplicated.

    Verifies the encounter exists and belongs to the tenant.
    """
    encounter = _get_encounter(db, tenant_id=tenant_id, encounter_id=encounter_id)
    if encounter is None:
        raise ValueError(
            f"Encounter {encounter_id} not found or not in tenant {tenant_id}"
        )

    with db.begin_nested():
        existing = db.scalar(
            select(ValidationResult).where(
                ValidationResult.encounter_id == encounter_id,
                ValidationResult.tenant_id == tenant_id,
            )
        )
        if existing is not None:
            vr = existing
            vr.generation_run_id = generation_run_id
            vr.status = result.status
            vr.can_proceed_to_review = result.can_proceed_to_review
            vr.summary = result.summary or None
            vr.issues = [
                {
                    "severity": issue.severity,
                    "field": issue.field,
                    "description": issue.description,
                    "source_references": list(issue.source_references),
                    "section": issue.section,
                }
                for issue in result.issues
            ]
            # Remove old validation issues to avoid duplicates on retry
            db.query(ValidationIssue).filter(
                ValidationIssue.validation_result_id == vr.id
            ).delete(synchronize_session=False)
            db.flush()
        else:
            vr = ValidationResult(
                tenant_id=tenant_id,
                encounter_id=encounter_id,
                generation_run_id=generation_run_id,
                status=result.status,
                can_proceed_to_review=result.can_proceed_to_review,
                summary=result.summary or None,
                issues=[
                    {
                        "severity": issue.severity,
                        "field": issue.field,
                        "description": issue.description,
                        "source_references": list(issue.source_references),
                        "section": issue.section,
                    }
                    for issue in result.issues
                ],
            )
            db.add(vr)
            db.flush()

        for issue in result.issues:
            db.add(
                ValidationIssue(
                    validation_result_id=vr.id,
                    severity=issue.severity,
                    field=issue.field,
                    description=issue.description,
                    source_references=list(issue.source_references),
                    section=issue.section,
                )
            )

    return vr


# ---------------------------------------------------------------------------
# Draft version persistence
# ---------------------------------------------------------------------------


def _allocate_next_version_number(
    db: Session, *, tenant_id: UUID, encounter_id: UUID
) -> int:
    """Allocate the next draft version number for an encounter.

    Finds the maximum existing version_number for this encounter and
    returns max + 1. If no versions exist, returns 1.

    Note: This is an application-level allocation. Concurrent requests
    could theoretically allocate the same version number; the database
    unique constraint on (encounter_id, version_number) will reject the
    second insert, and the caller should handle that conflict.
    """
    max_version = db.scalar(
        select(DraftVersion.version_number)
        .where(
            DraftVersion.encounter_id == encounter_id,
            DraftVersion.tenant_id == tenant_id,
        )
        .order_by(DraftVersion.version_number.desc())
        .limit(1)
    )
    return (max_version or 0) + 1


def save_draft_version(
    db: Session,
    *,
    tenant_id: UUID,
    encounter_id: UUID,
    generation_run_id: UUID,
    source_references: list[str],
    content: dict | None = None,
    max_retries: int = 3,
) -> DraftVersion:
    """Persist a new draft version atomically, idempotent by generation_run_id.

    Runs inside a savepoint so a failure rolls back only this operation.

    If a DraftVersion already exists for the given generation_run_id, the
    existing version is returned rather than creating a duplicate.

    Retries version-number allocation up to max_retries times if concurrent
    workers conflict on the unique (encounter_id, version_number) constraint.

    Clinical safety:
    - The draft version status is always "draft" (never "approved").
    - Approved draft versions are protected by a database trigger and
      cannot be modified or transitioned away from "approved".
    - Historical draft versions are never overwritten.

    Verifies the encounter exists and belongs to the tenant.
    """
    encounter = _get_encounter(db, tenant_id=tenant_id, encounter_id=encounter_id)
    if encounter is None:
        logger.warning(
            "save_draft_version.encounter_not_found",
            extra={
                "operation": "save_draft_version",
                "stage": "encounter_lookup",
                "exception_class": "ValueError",
                "encounter_id": str(encounter_id),
                "tenant_id": str(tenant_id),
                "error_message": "Encounter not found or not in tenant",
            },
        )
        raise ValueError(
            f"Encounter {encounter_id} not found or not in tenant {tenant_id}"
        )

    generation = db.scalar(select(GenerationRun).where(
        GenerationRun.id == generation_run_id,
        GenerationRun.tenant_id == tenant_id,
        GenerationRun.encounter_id == encounter_id,
    ))
    if generation is None:
        logger.warning(
            "save_draft_version.generation_run_not_found",
            extra={
                "operation": "save_draft_version",
                "stage": "generation_run_lookup",
                "exception_class": "ValueError",
                "encounter_id": str(encounter_id),
                "tenant_id": str(tenant_id),
                "error_message": "Generation run not found for this tenant and encounter",
            },
        )
        raise ValueError("Generation run not found for this tenant and encounter")

    if content is not None:
        sections = content.get("sections") if isinstance(content, dict) else None
        if (
            not isinstance(content, dict)
            or content.get("status") != "draft"
            or content.get("requires_clinician_review") is not True
            or not isinstance(sections, dict)
            or not any(
                isinstance(section, dict) and isinstance(section.get("text"), str)
                and section["text"].strip()
                for section in sections.values()
            )
        ):
            logger.warning(
                "save_draft_version.content_validation_failed",
                extra={
                    "operation": "save_draft_version",
                    "stage": "content_validation",
                    "exception_class": "ValueError",
                    "encounter_id": str(encounter_id),
                    "tenant_id": str(tenant_id),
                    "error_message": "Only a non-empty reviewable draft can be persisted",
                },
            )
            raise ValueError("Only a non-empty reviewable draft can be persisted")

    sp = db.begin_nested()
    try:
        existing = db.scalar(select(DraftVersion).where(
            DraftVersion.generation_id == generation_run_id,
            DraftVersion.tenant_id == tenant_id,
            DraftVersion.encounter_id == encounter_id,
        ))
        if existing is not None:
            if content is not None and existing.status == "draft" and not existing.content:
                existing.content = content
                existing.source_references = list(source_references)
                db.flush()
            sp.commit()
            return existing

        # Lock the parent Encounter row (encounter_id + tenant_id) before
        # allocating the next draft version. This serializes concurrent
        # first-draft creation for the same encounter, even when no
        # DraftVersion row exists yet to lock. Tenant isolation is preserved
        # because the lock only covers this tenant's encounter row.
        db.execute(
            select(Encounter)
            .where(
                Encounter.id == encounter_id,
                Encounter.tenant_id == tenant_id,
            )
            .with_for_update()
        )

        last_error: Exception | None = None
        for attempt in range(max_retries):
            try:
                version_number = _allocate_next_version_number(
                    db, tenant_id=tenant_id, encounter_id=encounter_id
                )

                # Pre-check for a version-number conflict before issuing the
                # INSERT. This avoids db.flush() raising IntegrityError, which
                # would poison the outer transaction and destroy the
                # GenerationRun created earlier in the pipeline.
                conflict = db.scalar(select(DraftVersion).where(
                    DraftVersion.encounter_id == encounter_id,
                    DraftVersion.tenant_id == tenant_id,
                    DraftVersion.version_number == version_number,
                ))
                if conflict is not None:
                    # Version number is taken; retry with a fresh allocation.
                    continue

                draft_version = DraftVersion(
                    tenant_id=tenant_id,
                    encounter_id=encounter_id,
                    generation_id=generation_run_id,
                    version_number=version_number,
                    status="draft",
                    content=content or {},
                    source_references=list(source_references),
                )
                db.add(draft_version)
                db.flush()

                record_event(
                    db,
                    action="encounter.ai_summary.draft.created",
                    resource_type="encounter",
                    outcome="success",
                    actor_user_id=None,
                    actor_type="system",
                    tenant_id=tenant_id,
                    resource_id=encounter_id,
                    new_status="draft",
                )

                sp.commit()
                return draft_version
            except IntegrityError as exc:
                # Fallback: flush raised IntegrityError despite lock + pre-check
                # (true race condition). The flush may have already rolled back
                # the transaction, so sp.rollback() can fail on a closed
                # transaction. Record the error and retry with a fresh
                # max+1 allocation.
                last_error = exc
                logger.warning(
                    "save_draft_version.integrity_error",
                    extra={
                        "operation": "save_draft_version",
                        "stage": "version_insert",
                        "exception_class": type(exc).__name__,
                        "encounter_id": str(encounter_id),
                        "tenant_id": str(tenant_id),
                        "error_message": str(exc)[:200],
                    },
                )
                try:
                    sp.rollback()
                except Exception:
                    pass
                # Another worker allocated the same version; retry with
                # a fresh max+1 allocation.
        raise last_error if last_error else ValueError(
            f"Failed to allocate draft version after {max_retries} attempts"
        )
    finally:
        try:
            sp.close()
        except Exception:
            pass


# ---------------------------------------------------------------------------
# Processing job lifecycle
# ---------------------------------------------------------------------------


def create_processing_job(
    db: Session,
    *,
    tenant_id: UUID,
    encounter_id: UUID,
    job_type: str,
) -> ProcessingJob:
    """Create a new processing job in 'queued' status.

    Idempotent: if an active (queued or running) job already exists for the
    same (tenant_id, encounter_id, job_type), returns that existing job
    instead of creating a duplicate.

    Uses a database-level partial unique index plus SELECT FOR UPDATE to
    prevent concurrent creation of duplicate jobs. If two workers attempt to
    create simultaneously, one succeeds and the other catches the uniqueness
    violation, then returns the existing active job.
    """
    # Lock any existing active jobs for this encounter to prevent races
    existing = db.scalar(
        select(ProcessingJob)
        .where(
            ProcessingJob.tenant_id == tenant_id,
            ProcessingJob.encounter_id == encounter_id,
            ProcessingJob.job_type == job_type,
            ProcessingJob.status.in_(("queued", "running")),
        )
        .order_by(ProcessingJob.created_at.desc())
        .with_for_update()
    )
    if existing is not None:
        return existing

    try:
        job = ProcessingJob(
            tenant_id=tenant_id,
            encounter_id=encounter_id,
            job_type=job_type,
            status="queued",
            retry_count=0,
        )
        db.add(job)
        db.flush()
        return job
    except IntegrityError:
        # Another worker inserted concurrently; roll back this insert and
        # return the existing active job instead.
        db.rollback()
        existing = db.scalar(
            select(ProcessingJob)
            .where(
                ProcessingJob.tenant_id == tenant_id,
                ProcessingJob.encounter_id == encounter_id,
                ProcessingJob.job_type == job_type,
                ProcessingJob.status.in_(("queued", "running")),
            )
            .order_by(ProcessingJob.created_at.desc())
        )
        if existing is not None:
            return existing
        raise


def claim_processing_job(
    db: Session,
    *,
    job_id: UUID,
) -> ProcessingJob | None:
    """Atomically claim a queued job, transitioning it to 'running'.

    Uses SELECT FOR UPDATE to ensure only one worker can claim a job.
    Returns None if the job is not found or not in 'queued' status.

    Generates a fresh execution UUID on every successful claim and stores
    it on ProcessingJob.execution_id so that all records persisted during
    this execution can be correlated to this attempt.
    """
    job = db.scalar(
        select(ProcessingJob)
        .where(
            ProcessingJob.id == job_id,
            ProcessingJob.status == "queued",
        )
        .with_for_update()
    )
    if job is None:
        return None

    now = datetime.now(timezone.utc)
    job.status = "running"
    job.started_at = now
    job.execution_id = uuid4()
    db.flush()
    return job


def complete_processing_job(
    db: Session,
    *,
    job_id: UUID,
    execution_id: UUID | None = None,
) -> ProcessingJob | None:
    """Mark a job as completed, optionally guarded by its execution UUID.

    Batch workers always supply execution_id. A stale worker then cannot
    complete a newer retry after its queue lease has expired.
    """
    statement = select(ProcessingJob).where(ProcessingJob.id == job_id)
    if execution_id is not None:
        statement = statement.where(
            ProcessingJob.status == "running",
            ProcessingJob.execution_id == execution_id,
        )
    job = db.scalar(statement.with_for_update())
    if job is None:
        return None
    job.status = "completed"
    job.completed_at = datetime.now(timezone.utc)
    db.flush()
    return job


def fail_processing_job(
    db: Session,
    *,
    job_id: UUID,
    failure_details: str,
    increment_retry: bool = True,
    execution_id: UUID | None = None,
) -> ProcessingJob | None:
    """Mark a job as failed, optionally guarded by its execution UUID.

    Does not automatically retry; the caller decides whether to re-queue.
    A stale batch worker cannot fail a job that has already been reclaimed by
    a newer execution.
    """
    statement = select(ProcessingJob).where(ProcessingJob.id == job_id)
    if execution_id is not None:
        statement = statement.where(
            ProcessingJob.status == "running",
            ProcessingJob.execution_id == execution_id,
        )
    job = db.scalar(statement.with_for_update())
    if job is None:
        return None
    job.status = "failed"
    job.failure_details = failure_details
    job.completed_at = datetime.now(timezone.utc)
    if increment_retry:
        job.retry_count = (job.retry_count or 0) + 1
    db.flush()
    return job


def retry_processing_job(
    db: Session,
    *,
    job_id: UUID,
) -> ProcessingJob | None:
    """Re-queue a failed job for retry, if retries remain.

    Returns None if the job has exhausted its max_retries.
    """
    job = db.get(ProcessingJob, job_id)
    if job is None:
        raise ValueError(f"ProcessingJob {job_id} not found")
    if job.status != "failed":
        return None
    max_retries = job.max_retries if job.max_retries is not None else 3
    if job.retry_count >= max_retries:
        return None
    job.status = "queued"
    job.completed_at = None
    job.failure_details = None
    job.execution_id = None
    db.flush()
    return job
