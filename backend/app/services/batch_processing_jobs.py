"""Durable PostgreSQL queue and lease helpers for patient batch processing.

Queue state is stored on PatientBatchItem and linked to the existing
ProcessingJob row for each encounter. PostgreSQL row locks with SKIP LOCKED
allow multiple worker processes to claim different patients safely.
"""
from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from threading import Event
from typing import Callable
from uuid import UUID, uuid4

from sqlalchemy import and_, or_, select, text, update
from sqlalchemy.orm import Session

from app.core.config import settings
from app.models import PatientBatch, PatientBatchItem, ProcessingJob
from app.services.ai.repository import (
    claim_processing_job,
    fail_processing_job,
    retry_processing_job,
)
from app.services.audit import record_event

logger = logging.getLogger("batch_processing_jobs")


@dataclass(frozen=True)
class BatchProcessingClaim:
    batch_id: UUID
    item_id: UUID
    tenant_id: UUID
    encounter_id: UUID
    processing_job_id: UUID
    processing_execution_id: UUID
    lease_token: UUID


def set_worker_tenant_context(db: Session, tenant_id: UUID) -> None:
    """Apply tenant RLS context to a worker transaction."""
    if db.get_bind().dialect.name == "postgresql":
        db.execute(
            text("SELECT set_config('myapp.tenant_id', :tenant_id, true)"),
            {"tenant_id": str(tenant_id)},
        )
        db.execute(text("SELECT set_config('myapp.user_id', NULL, true)"))
        db.execute(text("SELECT set_config('myapp.is_platform_admin', 'false', true)"))
    db.info["tenant_id"] = tenant_id


def _set_queue_reader_context(db: Session) -> None:
    """Allow the trusted worker process to claim queue rows across tenants."""
    if db.get_bind().dialect.name == "postgresql":
        db.execute(
            text("SELECT set_config('myapp.is_platform_admin', 'true', true)")
        )


def _error_code(failure_details: str | None) -> str:
    safe = (failure_details or "").lower()
    if "lease expired" in safe:
        return "worker_lease_expired"
    if "quota exhausted" in safe:
        return "provider_quota_exhausted"
    if "authentication or permissions" in safe:
        return "provider_authentication"
    if "model not found or unavailable" in safe:
        return "provider_model_unavailable"
    if "storage" in safe or "r2" in safe:
        return "storage_failure"
    return "processing_failed"


def _is_automatic_retry_allowed(job: ProcessingJob) -> bool:
    details = (job.failure_details or "").lower()
    permanent = (
        "quota exhausted",
        "authentication or permissions",
        "model not found or unavailable",
    )
    if any(marker in details for marker in permanent):
        return False
    return (job.retry_count or 0) < (job.max_retries or 3)


def _retry_delay_seconds(attempt_count: int) -> int:
    exponent = max(0, attempt_count - 1)
    return min(
        settings.BATCH_PROCESSING_RETRY_BASE_SECONDS * (2 ** exponent),
        settings.BATCH_PROCESSING_RETRY_MAX_SECONDS,
    )


def _requeue_or_fail_item(
    db: Session,
    item: PatientBatchItem,
    job: ProcessingJob,
    *,
    now: datetime,
) -> None:
    """Requeue a recoverable failure or mark the item terminal."""
    previous_status = item.status
    failure_code = _error_code(job.failure_details)
    can_retry = (
        item.attempt_count < item.max_attempts
        and _is_automatic_retry_allowed(job)
    )
    retried = retry_processing_job(db, job_id=job.id) if can_retry else None
    item.last_error_code = failure_code
    item.locked_at = None
    item.lease_token = None
    if retried is not None:
        item.status = "queued"
        item.finished_at = None
        item.next_attempt_at = now + timedelta(
            seconds=_retry_delay_seconds(item.attempt_count)
        )
        record_event(
            db,
            action="patient_batch.item.retry_queued",
            resource_type="patient_batch_item",
            outcome="failure",
            actor_type="system",
            tenant_id=item.tenant_id,
            resource_id=item.id,
            reason_code=item.last_error_code,
            previous_status=previous_status,
            new_status="queued",
        )
    else:
        item.status = "failed"
        item.finished_at = now
        record_event(
            db,
            action="patient_batch.item.failed",
            resource_type="patient_batch_item",
            outcome="failure",
            actor_type="system",
            tenant_id=item.tenant_id,
            resource_id=item.id,
            reason_code=item.last_error_code,
            previous_status=previous_status,
            new_status="failed",
        )


def refresh_batch_status(db: Session, *, batch_id: UUID, tenant_id: UUID) -> str:
    """Recompute the aggregate batch state from its persisted item states."""
    # Serialize aggregate status recomputation. Different workers can
    # finish separate patients in the same batch concurrently; the batch lock
    # ensures the final writer observes each committed item transition.
    batch = db.scalar(
        select(PatientBatch)
        .where(
            PatientBatch.id == batch_id,
            PatientBatch.tenant_id == tenant_id,
        )
        .with_for_update()
    )
    if batch is None:
        raise ValueError("Patient batch is not available in the worker tenant context")
    items = db.scalars(
        select(PatientBatchItem).where(
            PatientBatchItem.batch_id == batch_id,
            PatientBatchItem.tenant_id == tenant_id,
        )
    ).all()
    states = [item.status for item in items]
    if any(state == "processing" for state in states):
        new_status = "processing"
    elif any(state in {"queued", "selected"} for state in states):
        new_status = "queued" if any(state == "queued" for state in states) else "created"
    elif states and all(state == "completed" for state in states):
        new_status = "completed"
    elif any(state == "completed" for state in states) and any(
        state in {"failed", "cancelled"} for state in states
    ):
        new_status = "partially_failed"
    elif states and all(state == "cancelled" for state in states):
        new_status = "cancelled"
    elif any(state == "failed" for state in states):
        new_status = "failed"
    else:
        new_status = batch.status
    batch.status = new_status
    return new_status


def claim_batch_item(db: Session) -> BatchProcessingClaim | None:
    """Atomically claim one due batch item and its linked ProcessingJob.

    A processing item with an expired lease is recovered before another item
    is claimed. Queue claims are committed before OCR/generation starts.
    """
    _set_queue_reader_context(db)
    now = datetime.now(timezone.utc)
    stale_before = now - timedelta(seconds=settings.BATCH_PROCESSING_LEASE_SECONDS)
    candidate = db.scalar(
        select(PatientBatchItem)
        .join(
            PatientBatch,
            (PatientBatch.id == PatientBatchItem.batch_id)
            & (PatientBatch.tenant_id == PatientBatchItem.tenant_id),
        )
        .where(
            PatientBatch.status.in_(("queued", "processing")),
            or_(
                and_(
                    PatientBatchItem.status == "queued",
                    PatientBatchItem.next_attempt_at <= now,
                ),
                and_(
                    PatientBatchItem.status == "processing",
                    or_(
                        PatientBatchItem.locked_at.is_(None),
                        PatientBatchItem.locked_at <= stale_before,
                    ),
                ),
            ),
        )
        .order_by(
            PatientBatchItem.next_attempt_at,
            PatientBatchItem.created_at,
            PatientBatchItem.id,
        )
        # Only lock the queue item row. Locking the joined PatientBatch
        # row would serialize patients within the same batch and defeat
        # configured per-patient worker concurrency.
        .with_for_update(skip_locked=True, of=PatientBatchItem)
        .limit(1)
    )
    if candidate is None:
        db.commit()
        return None

    item = candidate
    job = (
        db.scalar(
            select(ProcessingJob)
            .where(
                ProcessingJob.id == item.processing_job_id,
                ProcessingJob.tenant_id == item.tenant_id,
                ProcessingJob.encounter_id == item.encounter_id,
                ProcessingJob.job_type == "discharge_summary_generation",
            )
            .with_for_update()
        )
        if item.processing_job_id is not None
        else None
    )
    if job is None:
        item.status = "failed"
        item.last_error_code = "processing_job_missing"
        item.finished_at = now
        item.locked_at = None
        item.lease_token = None
        refresh_batch_status(db, batch_id=item.batch_id, tenant_id=item.tenant_id)
        db.commit()
        return None

    if item.status == "processing":
        # Lease expired. A completed job means the worker finished the
        # clinical pipeline but died before updating the batch item.
        if job.status == "completed":
            item.status = "completed"
            item.last_error_code = None
            item.finished_at = now
            item.locked_at = None
            item.lease_token = None
        elif job.status == "running":
            fail_processing_job(
                db,
                job_id=job.id,
                failure_details="Batch processing worker lease expired.",
                increment_retry=True,
                execution_id=job.execution_id,
            )
            _requeue_or_fail_item(db, item, job, now=now)
        elif job.status == "failed":
            _requeue_or_fail_item(db, item, job, now=now)
        elif job.status == "queued":
            # The queue job was not claimed; clear the stale item lease and
            # let the normal queued branch claim it on the next poll.
            item.status = "queued"
            item.locked_at = None
            item.lease_token = None
            item.next_attempt_at = now
        else:
            item.status = "failed"
            item.last_error_code = "processing_job_cancelled"
            item.finished_at = now
            item.locked_at = None
            item.lease_token = None
        refresh_batch_status(db, batch_id=item.batch_id, tenant_id=item.tenant_id)
        db.commit()
        return None

    if job.status == "completed":
        item.status = "completed"
        item.finished_at = now
        item.last_error_code = None
        refresh_batch_status(db, batch_id=item.batch_id, tenant_id=item.tenant_id)
        db.commit()
        return None

    if job.status == "failed":
        _requeue_or_fail_item(db, item, job, now=now)
        refresh_batch_status(db, batch_id=item.batch_id, tenant_id=item.tenant_id)
        db.commit()
        return None

    if job.status == "running":
        # A single-patient request may have claimed the same persisted job.
        # Let it finish, then reconcile this batch item on the next poll.
        item.next_attempt_at = now + timedelta(seconds=30)
        db.commit()
        return None

    if job.status != "queued":
        item.status = "failed"
        item.last_error_code = "processing_job_unavailable"
        item.finished_at = now
        refresh_batch_status(db, batch_id=item.batch_id, tenant_id=item.tenant_id)
        db.commit()
        return None

    claimed_job = claim_processing_job(db, job_id=job.id)
    if claimed_job is None:
        db.commit()
        return None

    token = uuid4()
    item.status = "processing"
    item.attempt_count = (item.attempt_count or 0) + 1
    item.locked_at = now
    item.lease_token = token
    item.last_error_code = None
    batch = db.get(PatientBatch, item.batch_id)
    if batch is not None:
        batch.status = "processing"
    record_event(
        db,
        action="patient_batch.item.started",
        resource_type="patient_batch_item",
        outcome="success",
        actor_type="system",
        tenant_id=item.tenant_id,
        resource_id=item.id,
        previous_status="queued",
        new_status="processing",
    )
    claim = BatchProcessingClaim(
        batch_id=item.batch_id,
        item_id=item.id,
        tenant_id=item.tenant_id,
        encounter_id=item.encounter_id,
        processing_job_id=claimed_job.id,
        processing_execution_id=claimed_job.execution_id,
        lease_token=token,
    )
    db.commit()
    return claim


def maintain_batch_item_lease(
    session_factory: Callable[[], Session],
    *,
    claim: BatchProcessingClaim,
    stop: Event,
    lost: Event,
) -> None:
    """Renew the item lease while OCR and clinical generation are running."""
    interval = max(5.0, min(30.0, settings.BATCH_PROCESSING_LEASE_SECONDS / 3))
    while not stop.wait(interval):
        try:
            with session_factory() as db:
                set_worker_tenant_context(db, claim.tenant_id)
                now = datetime.now(timezone.utc)
                changed = db.execute(
                    update(PatientBatchItem)
                    .where(
                        PatientBatchItem.id == claim.item_id,
                        PatientBatchItem.tenant_id == claim.tenant_id,
                        PatientBatchItem.status == "processing",
                        PatientBatchItem.lease_token == claim.lease_token,
                    )
                    .values(locked_at=now, updated_at=now)
                    .execution_options(synchronize_session=False)
                )
                db.commit()
                if changed.rowcount != 1:
                    lost.set()
                    return
        except Exception as exc:
            logger.warning(
                "batch worker lease heartbeat failed error_type=%s",
                type(exc).__name__,
            )
            lost.set()
            return


def settle_batch_item(
    db: Session,
    *,
    claim: BatchProcessingClaim,
) -> bool:
    """Persist completion/retry/failure for the current lease owner."""
    set_worker_tenant_context(db, claim.tenant_id)
    now = datetime.now(timezone.utc)
    item = db.scalar(
        select(PatientBatchItem)
        .where(
            PatientBatchItem.id == claim.item_id,
            PatientBatchItem.tenant_id == claim.tenant_id,
            PatientBatchItem.status == "processing",
            PatientBatchItem.lease_token == claim.lease_token,
        )
        .with_for_update()
    )
    if item is None:
        db.rollback()
        return False
    job = db.scalar(
        select(ProcessingJob).where(
            ProcessingJob.id == claim.processing_job_id,
            ProcessingJob.tenant_id == claim.tenant_id,
            ProcessingJob.encounter_id == claim.encounter_id,
        )
    )
    if job is None:
        item.status = "failed"
        item.last_error_code = "processing_job_missing"
        item.finished_at = now
        item.locked_at = None
        item.lease_token = None
        record_event(
            db,
            action="patient_batch.item.failed",
            resource_type="patient_batch_item",
            outcome="failure",
            actor_type="system",
            tenant_id=claim.tenant_id,
            resource_id=item.id,
            reason_code=item.last_error_code,
            previous_status="processing",
            new_status="failed",
        )
    elif job.status == "completed":
        item.status = "completed"
        item.last_error_code = None
        item.finished_at = now
        item.locked_at = None
        item.lease_token = None
        record_event(
            db,
            action="patient_batch.item.completed",
            resource_type="patient_batch_item",
            outcome="success",
            actor_type="system",
            tenant_id=claim.tenant_id,
            resource_id=item.id,
            previous_status="processing",
            new_status="completed",
        )
    elif job.status == "failed":
        _requeue_or_fail_item(db, item, job, now=now)
    else:
        # A pipeline return without a terminal job state is not success.
        failed_job = fail_processing_job(
            db,
            job_id=claim.processing_job_id,
            failure_details="Batch pipeline returned without a terminal processing-job state.",
            increment_retry=True,
            execution_id=claim.processing_execution_id,
        )
        if failed_job is None:
            db.rollback()
            return False
        _requeue_or_fail_item(db, item, job, now=now)

    refresh_batch_status(db, batch_id=claim.batch_id, tenant_id=claim.tenant_id)
    db.commit()
    return True
