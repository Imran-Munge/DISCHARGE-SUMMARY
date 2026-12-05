"""Dedicated worker for durable multi-patient discharge-summary batches.

Run from the backend directory:
    python -m app.services.batch_processing_worker

The worker uses the application's PostgreSQL database as its durable queue.
It does not expose an HTTP endpoint and does not make external AI API calls.
"""
from __future__ import annotations

import logging
import signal
from concurrent.futures import FIRST_COMPLETED, Future, ThreadPoolExecutor, wait
from threading import Event, Thread

from sqlalchemy import select

from app.core.config import settings
from app.db.session import SessionLocal
from app.services.ai.dependencies import get_deterministic_pipeline_orchestrator
from app.services.ai.repository import fail_processing_job
from app.models import PatientBatchItem, ProcessingJob
from app.services.batch_processing_jobs import (
    BatchProcessingClaim,
    claim_batch_item,
    maintain_batch_item_lease,
    settle_batch_item,
    set_worker_tenant_context,
)

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s %(name)s %(message)s",
)
logger = logging.getLogger("batch_processing_worker")


def process_claimed_batch_item(claim: BatchProcessingClaim) -> None:
    """Run one patient's existing pipeline under a persisted queue lease."""
    stop_heartbeat = Event()
    lease_lost = Event()
    heartbeat = Thread(
        target=maintain_batch_item_lease,
        args=(SessionLocal,),
        kwargs={
            "claim": claim,
            "stop": stop_heartbeat,
            "lost": lease_lost,
        },
        daemon=True,
    )
    heartbeat.start()

    def stop_lease_heartbeat() -> None:
        stop_heartbeat.set()
        heartbeat.join(timeout=5)
        if heartbeat.is_alive():
            # Do not persist pipeline output or mutate a job after we can no
            # longer prove that this worker still owns the lease.
            lease_lost.set()

    db = SessionLocal()
    try:
        set_worker_tenant_context(db, claim.tenant_id)
        orchestrator = get_deterministic_pipeline_orchestrator()
        orchestrator.process_encounter_with_job(
            db=db,
            tenant_id=claim.tenant_id,
            encounter_id=claim.encounter_id,
            processing_job_id=claim.processing_job_id,
            processing_execution_id=claim.processing_execution_id,
        )
        stop_lease_heartbeat()
        if lease_lost.is_set():
            db.rollback()
            logger.warning(
                "batch result discarded after lease loss item_id=%s",
                claim.item_id,
            )
            return
        settle_batch_item(db, claim=claim)
    except Exception as exc:
        # The pipeline records its own expected failures. For an unexpected
        # worker exception, roll back uncommitted clinical output and leave a
        # short, non-PHI failure marker on the durable processing job.
        stop_lease_heartbeat()
        try:
            db.rollback()
            if not lease_lost.is_set():
                set_worker_tenant_context(db, claim.tenant_id)
                owned_item = db.scalar(
                    select(PatientBatchItem)
                    .where(
                        PatientBatchItem.id == claim.item_id,
                        PatientBatchItem.tenant_id == claim.tenant_id,
                        PatientBatchItem.status == "processing",
                        PatientBatchItem.lease_token == claim.lease_token,
                    )
                    .with_for_update()
                )
                job = db.scalar(
                    select(ProcessingJob)
                    .where(
                        ProcessingJob.id == claim.processing_job_id,
                        ProcessingJob.tenant_id == claim.tenant_id,
                        ProcessingJob.encounter_id == claim.encounter_id,
                        ProcessingJob.status.in_(("running", "failed")),
                        ProcessingJob.execution_id == claim.processing_execution_id,
                    )
                    .with_for_update()
                )
                if owned_item is not None and job is not None:
                    if job.status == "running":
                        fail_processing_job(
                            db,
                            job_id=job.id,
                            failure_details="Batch worker encountered an unexpected execution error.",
                            increment_retry=True,
                            execution_id=claim.processing_execution_id,
                        )
                        db.commit()
                    settle_batch_item(db, claim=claim)
                else:
                    db.rollback()
            else:
                db.rollback()
        except Exception as settle_error:
            db.rollback()
            logger.error(
                "batch item settlement failed item_id=%s error_type=%s",
                claim.item_id,
                type(settle_error).__name__,
            )
        logger.error(
            "batch item execution failed item_id=%s error_type=%s",
            claim.item_id,
            type(exc).__name__,
        )
    finally:
        stop_lease_heartbeat()
        db.close()


def run_worker(stop_event: Event | None = None) -> None:
    """Poll and execute up to the configured number of patients concurrently."""
    stop = stop_event or Event()
    max_workers = settings.BATCH_PROCESSING_MAX_CONCURRENCY
    poll_seconds = settings.BATCH_PROCESSING_WORKER_POLL_SECONDS

    logger.info(
        "batch worker started max_concurrency=%s poll_seconds=%s",
        max_workers,
        poll_seconds,
    )
    with ThreadPoolExecutor(
        max_workers=max_workers,
        thread_name_prefix="batch-patient",
    ) as executor:
        running: set[Future] = set()
        while not stop.is_set():
            try:
                # Fill available worker slots with distinct, atomically claimed
                # patient items. PostgreSQL SKIP LOCKED supports multiple replicas.
                while not stop.is_set() and len(running) < max_workers:
                    with SessionLocal() as db:
                        claim = claim_batch_item(db)
                    if claim is None:
                        break
                    running.add(executor.submit(process_claimed_batch_item, claim))

                if running:
                    completed, running = wait(
                        running,
                        timeout=poll_seconds,
                        return_when=FIRST_COMPLETED,
                    )
                    for future in completed:
                        try:
                            future.result()
                        except Exception as exc:
                            # A task must not terminate the queue consumer.
                            logger.error(
                                "batch worker task exited unexpectedly error_type=%s",
                                type(exc).__name__,
                            )
                else:
                    stop.wait(poll_seconds)
            except Exception as exc:
                # Database/queue outages are transient. Keep the consumer alive
                # and retry on the next poll without logging connection strings.
                logger.error(
                    "batch worker queue iteration failed error_type=%s",
                    type(exc).__name__,
                )
                stop.wait(poll_seconds)

    logger.info("batch worker stopped; in-flight patient jobs have drained")


def main() -> None:
    stop = Event()

    def request_shutdown(signum, _frame) -> None:
        logger.info("batch worker received shutdown signal=%s", signum)
        stop.set()

    signal.signal(signal.SIGTERM, request_shutdown)
    signal.signal(signal.SIGINT, request_shutdown)
    run_worker(stop)


if __name__ == "__main__":
    main()
