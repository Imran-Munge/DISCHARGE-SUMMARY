from __future__ import annotations

from datetime import datetime, timedelta, timezone
from threading import Event
from typing import Callable
from uuid import UUID

from sqlalchemy import select, text, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.config import settings
from app.models import UploadObject, UploadScanJob
from app.services.audit import record_event
from app.services.r2_storage import R2Storage
from app.services.storage_factory import get_upload_storage, finalize_upload


def _is_postgresql(db: Session) -> bool:
    return db.get_bind().dialect.name == "postgresql"


def enqueue_upload_scan(db: Session, *, upload_id: UUID, tenant_id: UUID) -> UploadScanJob:
    """Idempotently enqueue a quarantined upload in the upload transaction.

    Used by the upload API (which runs with tenant context and direct table
    access). The scanner worker uses enqueue_backfill() instead.
    """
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


def enqueue_backfill(db: Session, limit: int) -> int:
    """Backfill old quarantined uploads.

    On PostgreSQL, delegates to public.enqueue_backfill() SECURITY DEFINER
    function. On SQLite (tests), falls back to direct SQLAlchemy access.
    """
    if _is_postgresql(db):
        result = db.execute(
            text("SELECT public.enqueue_backfill(:batch_limit)"),
            {"batch_limit": limit},
        )
        db.commit()
        return int(result.scalar())

    # SQLite fallback (tests only): direct table access
    rows = db.execute(
        select(UploadObject.id, UploadObject.tenant_id).outerjoin(
            UploadScanJob, UploadScanJob.upload_id == UploadObject.id,
        )
        .where(UploadObject.status == "quarantined", UploadScanJob.id.is_(None))
        .order_by(UploadObject.created_at).limit(limit)
    ).all()
    count = 0
    for upload_id, tenant_id in rows:
        enqueue_upload_scan(db, upload_id=upload_id, tenant_id=tenant_id)
        count += 1
    if rows:
        db.commit()
    return count


def _claim_scan_job_postgresql(db: Session) -> tuple[UUID, UUID, UUID] | None:
    result = db.execute(text("SELECT * FROM public.claim_scan_job()")).fetchone()
    db.commit()
    if result is None:
        return None
    return result[0], result[1], result[2]


def _claim_scan_job_sqlite(db: Session) -> tuple[UUID, UUID, UUID] | None:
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
    token = UUID(int=0)  # SQLite fallback: deterministic token
    import uuid as _uuid
    token = _uuid.uuid4()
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


def claim_scan_job(db: Session) -> tuple[UUID, UUID, UUID] | None:
    """Claim the next due scan job.

    On PostgreSQL, uses the public.claim_scan_job() SECURITY DEFINER function.
    On SQLite (tests), falls back to direct SQLAlchemy access.
    """
    if _is_postgresql(db):
        return _claim_scan_job_postgresql(db)
    return _claim_scan_job_sqlite(db)


def _renew_scan_job_lease_postgresql(db: Session, *, job_id: UUID, token: UUID) -> bool:
    result = db.execute(
        text("SELECT public.renew_scan_job_lease(:job_id, :token)"),
        {"job_id": job_id, "token": token},
    )
    db.commit()
    return bool(result.scalar())


def _renew_scan_job_lease_sqlite(db: Session, *, job_id: UUID, token: UUID) -> bool:
    now = datetime.now(timezone.utc)
    not_expired_after = now - timedelta(seconds=settings.MALWARE_SCAN_LEASE_SECONDS)
    changed = db.execute(
        update(UploadScanJob)
        .where(
            UploadScanJob.id == job_id,
            UploadScanJob.status == "running",
            UploadScanJob.lease_token == token,
            UploadScanJob.locked_at >= not_expired_after,
        )
        .values(locked_at=now, updated_at=now)
        .execution_options(synchronize_session=False)
    )
    db.commit()
    return changed.rowcount == 1


def renew_scan_job_lease(db: Session, *, job_id: UUID, tenant_id: UUID, token: UUID) -> bool:
    """Extend a live lease.

    On PostgreSQL, uses the public.renew_scan_job_lease() SECURITY DEFINER
    function. On SQLite (tests), falls back to direct SQLAlchemy access.

    tenant_id is accepted for signature compatibility but the fencing/tenant
    validation is performed inside the database function (PostgreSQL) or by
    the WHERE clause (SQLite).
    """
    if _is_postgresql(db):
        return _renew_scan_job_lease_postgresql(db, job_id=job_id, token=token)
    return _renew_scan_job_lease_sqlite(db, job_id=job_id, token=token)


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


def _finish_scan_job_postgresql(db: Session, *, job_id: UUID, token: UUID, result: str,
                                error_code: str | None = None) -> bool:
    result_flag = db.execute(
        text("SELECT public.finish_scan_job(:job_id, :token, :result, :error_code)"),
        {
            "job_id": job_id,
            "token": token,
            "result": result,
            "error_code": error_code,
        },
    )
    db.commit()
    return bool(result_flag.scalar())


def _finish_scan_job_sqlite(db: Session, *, job_id: UUID, token: UUID, result: str,
                            error_code: str | None = None) -> bool:
    job = db.scalar(select(UploadScanJob).where(UploadScanJob.id == job_id).with_for_update())
    if job is None or job.status != "running" or job.lease_token != token:
        return False
    upload = db.scalar(select(UploadObject).where(
        UploadObject.id == job.upload_id,
        UploadObject.tenant_id == job.tenant_id,
    ).with_for_update())
    if upload is None or upload.status != "quarantined":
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
        # For R2, promote the object from quarantine to final location when clean
        if result == "clean":
            storage = get_upload_storage()
            if isinstance(storage, R2Storage):
                final_key = finalize_upload(upload.storage_key, job.tenant_id)
                upload.storage_key = final_key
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


def finish_scan_job(db: Session, *, job_id: UUID, token: UUID, result: str,
                    error_code: str | None = None) -> bool:
    """Complete a scan job.

    On PostgreSQL, uses the public.finish_scan_job() SECURITY DEFINER function.
    On SQLite (tests), falls back to direct SQLAlchemy access.

    The function validates job status, lease ownership, upload quarantine
    status, and allowed state transitions atomically with audit recording.
    """
    if _is_postgresql(db):
        return _finish_scan_job_postgresql(db, job_id=job_id, token=token, result=result,
                                           error_code=error_code)
    return _finish_scan_job_sqlite(db, job_id=job_id, token=token, result=result,
                                   error_code=error_code)


def _get_upload_for_scan_postgresql(db: Session, *, job_id: UUID, token: UUID) -> tuple | None:
    result = db.execute(
        text("SELECT * FROM public.get_upload_for_scan(:job_id, :token)"),
        {"job_id": job_id, "token": token},
    )
    db.commit()
    row = result.fetchone()
    return row


def _get_upload_for_scan_sqlite(db: Session, *, job_id: UUID, token: UUID) -> tuple | None:
    job = db.scalar(select(UploadScanJob).where(
        UploadScanJob.id == job_id,
        UploadScanJob.status == "running",
        UploadScanJob.lease_token == token,
    ).with_for_update())
    if job is None:
        return None
    row = db.execute(select(
        UploadObject.storage_key, UploadObject.content_type,
        UploadObject.expected_bytes, UploadObject.checksum_sha256,
    ).where(
        UploadObject.id == job.upload_id,
        UploadObject.tenant_id == job.tenant_id,
        UploadObject.status == "quarantined",
    ).with_for_update()).one_or_none()
    return row


def get_upload_for_scan(db: Session, *, job_id: UUID, token: UUID) -> tuple | None:
    """Retrieve upload metadata for a claimed job.

    On PostgreSQL, uses the public.get_upload_for_scan() SECURITY DEFINER
    function. On SQLite (tests), falls back to direct SQLAlchemy access.

    Returns (storage_key, content_type, expected_bytes, checksum_sha256) or
    None if the job/lease is invalid or the upload is not quarantined.
    """
    if _is_postgresql(db):
        return _get_upload_for_scan_postgresql(db, job_id=job_id, token=token)
    return _get_upload_for_scan_sqlite(db, job_id=job_id, token=token)
