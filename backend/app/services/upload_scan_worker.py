"""Run as a separate process: python -m app.services.upload_scan_worker"""
from __future__ import annotations

import logging
import time
from threading import Event, Thread

from app.core.config import settings
from app.core.performance import record_duration
from app.db.scan_worker_session import ScanWorkerSessionLocal
from app.services.storage_factory import read_upload, validate_upload
from app.services.malware_scanner import MalwareDetected, ScannerUnavailable, scan_bytes
from app.services.upload_scan_jobs import (
    claim_scan_job,
    enqueue_backfill,
    finish_scan_job,
    get_upload_for_scan,
    maintain_scan_lease,
)
from app.services.storage import InvalidUpload, StorageUnavailable

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
logger = logging.getLogger("upload_scan_worker")


def process_one() -> bool:
    with ScanWorkerSessionLocal() as db:
        try:
            enqueue_backfill(db, settings.MALWARE_SCAN_BATCH_SIZE)
        except Exception:
            # Database connection issues (e.g. pooler auth block) are non-fatal;
            # log the full traceback for debugging but continue with the scan job.
            logger.exception("enqueue_backfill failed in scan worker iteration")
    with ScanWorkerSessionLocal() as db:
        claim = claim_scan_job(db)
    if claim is None:
        return False
    job_id, tenant_id, token = claim
    error = "scanner_error"
    result = "retry"
    with ScanWorkerSessionLocal() as db:
        upload = get_upload_for_scan(db, job_id=job_id, token=token)
        if upload is not None:
            # Copy only the needed metadata before releasing the DB session.
            asset_id, content_type = upload[0], upload[1]
            expected_bytes, checksum = upload[2], upload[3]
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
    scan_started_at = time.perf_counter()
    try:
        if not asset_id:
            raise StorageUnavailable("Quarantined upload metadata unavailable")
        content = read_upload(asset_id, content_type, tenant_id)
        validate_upload(content_type, expected_bytes, checksum, content)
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
        record_duration(
            "upload.validation_and_malware_scan",
            scan_started_at,
            outcome=result,
        )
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
            # Log the full traceback so operators can diagnose the root cause
            # without needing to tail the process output manually.
            logger.exception("scan worker iteration failed")
            time.sleep(settings.MALWARE_SCAN_WORKER_POLL_SECONDS)


if __name__ == "__main__":
    main()
