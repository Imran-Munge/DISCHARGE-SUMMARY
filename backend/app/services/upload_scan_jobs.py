from __future__ import annotations

from datetime import datetime, timedelta, timezone
from threading import Event
from typing import Callable
from uuid import UUID, uuid4

from sqlalchemy import select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.config import settings
from app.models import UploadObject, UploadScanJob
from app.services.audit import record_event


def enqueue_upload_scan(db: Session, *, upload_id: UUID, tenant_id: UUID) -> UploadScanJob:
    """Idempotently enqueue a quarantined upload in the upload transaction."""
    existing = db.scalar(select(UploadScanJob).where(UploadScanJob.upload_id == upload_id))
    if existing:
        return existing
    job = UploadScanJob(
        tenant_id=tenant_id, upload_id=upload_id, status="queued",
        max_attempts=settings.MALWARE_SCAN_MAX_ATTEMPTS,
    )
    try:
        with db.begin_nested():
            db.add(job)
            db.flush()
    except IntegrityError:
        # A concurrent completion/backfill won the unique upload_id insert.
        existing = db.scalar(select(UploadScanJob).where(UploadScanJob.upload_id == upload_id))
        if existing is None:
            raise
        return existing
    record_event(db, action="upload.scan_queued", resource_type="upload", outcome="success",
                 actor_type="system", tenant_id=tenant_id, resource_id=upload_id,
                 previous_status="quarantined", new_status="scan_queued")
    return job


def enqueue_existing_quarantined(db: Session, limit: int) -> int:
    """Backfill old quarantined uploads; never trusts them as clean."""
    rows = db.execute(
        select(UploadObject.id, UploadObject.tenant_id).outerjoin(
            UploadScanJob, UploadScanJob.upload_id == UploadObject.id,
        )
        .where(UploadObject.status == "quarantined", UploadScanJob.id.is_(None))
        .order_by(UploadObject.created_at).limit(limit)
    ).scalars().all()
    for upload_id, tenant_id in rows:
        enqueue_upload_scan(db, upload_id=upload_id, tenant_id=tenant_id)
    if rows:
        db.commit()
    return len(rows)


def claim_scan_job(db: Session) -> tuple[UUID, UUID, UUID] | None:
    now = datetime.now(timezone.utc)
    stale_before = now - timedelta(seconds=settings.MALWARE_SCAN_LEASE_SECONDS)
    job = db.scalar(
        select(UploadScanJob).where(
            ((UploadScanJob.status == "queued") & (UploadScanJob.next_attempt_at <= now))
            | (
                (UploadScanJob.status == "running")
                & ((UploadScanJob.locked_at.is_(None)) | (UploadScanJob.locked_at < stale_before))
            )
        ).order_by(UploadScanJob.next_attempt_at, UploadScanJob.created_at)
        .with_for_update(skip_locked=True).limit(1)
    )
    if job is None:
        return None
    if job.attempt_count >= job.max_attempts:
        previous = job.status
        job.status = "failed"
        job.last_error_code = "worker_lease_expired"
        job.finished_at = now
        job.locked_at = None
        job.lease_token = None
        record_event(db, action="upload.scan_job_failed", resource_type="upload", outcome="failure",
                     actor_type="system", tenant_id=job.tenant_id, resource_id=job.upload_id,
                     reason_code=job.last_error_code, previous_status=previous, new_status="failed")
        db.commit()
        return None
    token = uuid4()
    previous = job.status
    job.status = "running"
    job.locked_at = now
    job.lease_token = token
    job.attempt_count += 1
    record_event(db, action="upload.scan_started", resource_type="upload", outcome="success",
                 actor_type="system", tenant_id=job.tenant_id, resource_id=job.upload_id,
                 previous_status=previous, new_status="running")
    db.commit()
    return job.id, job.tenant_id, token


def renew_scan_job_lease(db: Session, *, job_id: UUID, tenant_id: UUID, token: UUID) -> bool:
    """Extend a live lease only when its fencing token still owns the job."""
    now = datetime.now(timezone.utc)
    not_expired_after = now - timedelta(seconds=settings.MALWARE_SCAN_LEASE_SECONDS)
    changed = db.execute(
        update(UploadScanJob)
        .where(
            UploadScanJob.id == job_id,
            UploadScanJob.tenant_id == tenant_id,
            UploadScanJob.status == "running",
            UploadScanJob.lease_token == token,
            UploadScanJob.locked_at >= not_expired_after,
        )
        .values(locked_at=now, updated_at=now)
        .execution_options(synchronize_session=False)
    )
    db.commit()
    return changed.rowcount == 1


def maintain_scan_lease(
    session_factory: Callable[[], Session],
    *,
    job_id: UUID,
    tenant_id: UUID,
    token: UUID,
    stop: Event,
    lost: Event,
) -> None:
    """Heartbeat a scan lease until stopped; uncertainty relinquishes ownership."""
    interval = max(0.25, settings.MALWARE_SCAN_LEASE_SECONDS / 3)
    while not stop.wait(interval):
        try:
            with session_factory() as db:
                if not renew_scan_job_lease(db, job_id=job_id, tenant_id=tenant_id, token=token):
                    lost.set()
                    return
        except Exception:
            lost.set()
            return


def finish_scan_job(db: Session, *, job_id: UUID, token: UUID, result: str,
                    error_code: str | None = None) -> bool:
    job = db.scalar(select(UploadScanJob).where(UploadScanJob.id == job_id).with_for_update())
    if job is None or job.status != "running" or job.lease_token != token:
        return False
    upload_status = db.scalar(select(UploadObject.status).where(
        UploadObject.id == job.upload_id,
        UploadObject.tenant_id == job.tenant_id,
    ).with_for_update())
    if upload_status != "quarantined":
        job.status = "failed"
        job.last_error_code = "upload_not_quarantined"
        job.finished_at = datetime.now(timezone.utc)
        record_event(db, action="upload.scan_job_failed", resource_type="upload", outcome="failure",
                     actor_type="system", tenant_id=job.tenant_id, resource_id=job.upload_id,
                     reason_code=job.last_error_code, previous_status="running", new_status="failed")
        db.commit()
        return False
    now = datetime.now(timezone.utc)
    if result in {"clean", "rejected"}:
        changed = db.execute(
            update(UploadObject)
            .where(
                UploadObject.id == job.upload_id,
                UploadObject.tenant_id == job.tenant_id,
                UploadObject.status == "quarantined",
            )
            .values(status=result, updated_at=now)
            .execution_options(synchronize_session=False)
        )
        if changed.rowcount != 1:
            db.rollback()
            return False
        job.status = result
        job.finished_at = now
        job.last_error_code = None
        record_event(db, action="upload.malware_scan", resource_type="upload",
                     outcome="success" if result == "clean" else "failure", actor_type="system",
                     tenant_id=job.tenant_id, resource_id=job.upload_id,
                     reason_code="malware_clean" if result == "clean" else "malware_detected",
                     previous_status="quarantined", new_status=result)
    else:
        job.last_error_code = error_code or "scanner_error"
        if job.attempt_count >= job.max_attempts:
            job.status = "failed"
            job.finished_at = now
            new_status = "failed"
        else:
            job.status = "queued"
            delay = min(settings.MALWARE_SCAN_RETRY_BASE_SECONDS * (2 ** max(0, job.attempt_count - 1)),
                        settings.MALWARE_SCAN_RETRY_MAX_SECONDS)
            job.next_attempt_at = now + timedelta(seconds=delay)
            new_status = "queued"
        job.locked_at = None
        record_event(db, action="upload.scan_retry" if new_status == "queued" else "upload.scan_job_failed",
                     resource_type="upload", outcome="failure", actor_type="system",
                     tenant_id=job.tenant_id, resource_id=job.upload_id,
                     reason_code=job.last_error_code, previous_status="running", new_status=new_status)
    job.lease_token = None
    db.commit()
    return True
