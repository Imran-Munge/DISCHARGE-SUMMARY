"""Run as a separate process: python -m app.services.upload_scan_worker"""
from __future__ import annotations

import logging
import time
from threading import Event, Thread

from sqlalchemy import select

from app.core.config import settings
from app.db.scan_worker_session import ScanWorkerSessionLocal
from app.models import UploadObject, UploadScanJob
from app.services.cloudinary_upload_storage import CloudinaryUploadStorage
from app.services.malware_scanner import MalwareDetected, ScannerUnavailable, scan_bytes
from app.services.upload_scan_jobs import (
    claim_scan_job,
    enqueue_existing_quarantined,
    finish_scan_job,
    maintain_scan_lease,
)
from app.services.upload_validation import InvalidUpload, StorageUnavailable

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
logger = logging.getLogger("upload_scan_worker")


def process_one() -> bool:
    with ScanWorkerSessionLocal() as db:
        enqueue_existing_quarantined(db, settings.MALWARE_SCAN_BATCH_SIZE)
    with ScanWorkerSessionLocal() as db:
        claim = claim_scan_job(db)
    if claim is None:
        return False
    job_id, tenant_id, token = claim
    error = "scanner_error"
    result = "retry"
    with ScanWorkerSessionLocal() as db:
        job = db.scalar(select(UploadScanJob).where(
            UploadScanJob.id == job_id, UploadScanJob.tenant_id == tenant_id,
        ))
        upload = db.execute(select(
            UploadObject.id, UploadObject.tenant_id, UploadObject.storage_key,
            UploadObject.content_type, UploadObject.expected_bytes, UploadObject.checksum_sha256,
        ).where(
            UploadObject.id == job.upload_id, UploadObject.tenant_id == tenant_id,
            UploadObject.status == "quarantined",
        )).one_or_none() if job else None
        if upload is not None:
            # Copy only the needed metadata before releasing the DB session.
            asset_id, content_type = upload.storage_key, upload.content_type
            expected_bytes, checksum = upload.expected_bytes, upload.checksum_sha256
        else:
            asset_id = content_type = checksum = ""
            expected_bytes = 0
    stop_heartbeat, lease_lost = Event(), Event()
    heartbeat = Thread(
        target=maintain_scan_lease,
        args=(ScanWorkerSessionLocal,),
        kwargs={
            "job_id": job_id, "tenant_id": tenant_id, "token": token,
            "stop": stop_heartbeat, "lost": lease_lost,
        },
        daemon=True,
    )
    heartbeat.start()
    try:
        if not asset_id:
            raise StorageUnavailable("Quarantined upload metadata unavailable")
        storage = CloudinaryUploadStorage()
        content = storage.read_private_object(asset_id, content_type)
        storage.validate(content_type, expected_bytes, checksum, content)
        scan_bytes(content)
        result = "clean"
    except MalwareDetected:
        result = "rejected"
    except InvalidUpload:
        result, error = "retry", "stored_object_validation_failed"
    except (StorageUnavailable, ScannerUnavailable):
        result, error = "retry", "storage_or_scanner_unavailable"
    except Exception:
        # Do not log exception text: provider/network errors can include private URLs.
        result, error = "retry", "unexpected_scan_error"
    finally:
        stop_heartbeat.set()
        heartbeat.join(timeout=1)
    if lease_lost.is_set():
        logger.info("scan result discarded because lease ownership was lost")
        return True
    with ScanWorkerSessionLocal() as db:
        finish_scan_job(db, job_id=job_id, token=token, result=result, error_code=error)
    logger.info("scan job completed with outcome=%s", result)
    return True


def main() -> None:
    while True:
        try:
            if not process_one():
                time.sleep(settings.MALWARE_SCAN_WORKER_POLL_SECONDS)
        except Exception:
            # Avoid exception details in logs; retry on the next poll.
            logger.error("scan worker iteration failed")
            time.sleep(settings.MALWARE_SCAN_WORKER_POLL_SECONDS)


if __name__ == "__main__":
    main()
