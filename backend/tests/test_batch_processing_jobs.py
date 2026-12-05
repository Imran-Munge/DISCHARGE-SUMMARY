"""Contract tests for the durable patient batch processing queue."""
from __future__ import annotations

import unittest
from datetime import datetime, timedelta, timezone
from threading import Event
from unittest.mock import MagicMock, patch
from uuid import uuid4

from sqlalchemy import create_engine, event, select
from sqlalchemy.orm import Session

from app.db.base import Base
from app.models import (
    DischargeSummary,
    Encounter,
    Patient,
    PatientBatch,
    PatientBatchItem,
    ProcessingJob,
    Tenant,
    User,
)
from app.services import batch_processing_worker
from app.services.batch_processing_jobs import (
    claim_batch_item,
    refresh_batch_status,
    settle_batch_item,
)


class BatchProcessingQueueTests(unittest.TestCase):
    def setUp(self):
        self.engine = create_engine("sqlite:///:memory:")

        @event.listens_for(self.engine, "connect")
        def enable_foreign_keys(connection, _record):
            cursor = connection.cursor()
            cursor.execute("PRAGMA foreign_keys=ON")
            cursor.close()

        Base.metadata.create_all(self.engine)

    def tearDown(self):
        Base.metadata.drop_all(self.engine)
        self.engine.dispose()

    def create_batch(self, db: Session, patient_count: int = 1):
        tenant = Tenant(name=f"Queue Hospital {uuid4().hex[:6]}", status="active")
        user = User(
            username=f"queue_{uuid4().hex[:8]}",
            email=f"{uuid4().hex[:8]}@example.invalid",
            status="active",
            email_verified=True,
        )
        db.add_all([tenant, user])
        db.flush()
        items = []
        for index in range(patient_count):
            patient = Patient(
                tenant_id=tenant.id,
                owner_user_id=user.id,
                patient_code=f"PT-{uuid4().hex[:10].upper()}",
                name=f"Queue Patient {index + 1}",
                phone=f"+91987654{index:04d}",
            )
            db.add(patient)
            db.flush()
            encounter = Encounter(
                tenant_id=tenant.id,
                patient_id=patient.id,
                encounter_number=f"ENC-{uuid4().hex[:8].upper()}",
                status="draft",
                created_by_user_id=user.id,
            )
            db.add(encounter)
            db.flush()
            summary = DischargeSummary(
                tenant_id=tenant.id,
                patient_id=patient.id,
                encounter_id=encounter.id,
                template_type="standard",
                status="draft",
                created_by_user_id=user.id,
                updated_by_user_id=user.id,
            )
            db.add(summary)
            job = ProcessingJob(
                tenant_id=tenant.id,
                encounter_id=encounter.id,
                job_type="discharge_summary_generation",
                status="queued",
                retry_count=0,
                max_retries=4,
            )
            db.add(job)
            db.flush()
            item = PatientBatchItem(
                tenant_id=tenant.id,
                batch_id=None,
                patient_id=patient.id,
                encounter_id=encounter.id,
                status="queued",
                processing_job_id=job.id,
                attempt_count=0,
                max_attempts=4,
                next_attempt_at=datetime.now(timezone.utc) - timedelta(seconds=1),
            )
            items.append((item, job))
        batch = PatientBatch(
            tenant_id=tenant.id,
            created_by_user_id=user.id,
            status="queued",
        )
        db.add(batch)
        db.flush()
        for item, _job in items:
            item.batch_id = batch.id
            db.add(item)
        db.commit()
        db.info["tenant_id"] = tenant.id
        return tenant, batch, items

    def test_queue_claim_is_durable_and_one_worker_owns_the_item(self):
        with Session(self.engine) as db:
            tenant, batch, items = self.create_batch(db)
            item, job = items[0]

            claim = claim_batch_item(db)
            self.assertIsNotNone(claim)
            self.assertEqual(claim.item_id, item.id)
            self.assertEqual(claim.tenant_id, tenant.id)
            self.assertEqual(claim.processing_job_id, job.id)
            self.assertEqual(claim.encounter_id, item.encounter_id)

            # A second poll cannot claim the same item while its lease is valid.
            self.assertIsNone(claim_batch_item(db))

            persisted_item = db.get(PatientBatchItem, item.id)
            persisted_job = db.get(ProcessingJob, job.id)
            self.assertEqual(persisted_item.status, "processing")
            self.assertEqual(persisted_item.attempt_count, 1)
            self.assertIsNotNone(persisted_item.lease_token)
            self.assertEqual(persisted_job.status, "running")
            self.assertIsNotNone(persisted_job.execution_id)
            self.assertEqual(db.get(PatientBatch, batch.id).status, "processing")

    def test_completed_pipeline_marks_only_its_patient_complete(self):
        with Session(self.engine) as db:
            _tenant, batch, items = self.create_batch(db, patient_count=2)
            first_item, _first_job = items[0]
            second_item, _second_job = items[1]
            claim = claim_batch_item(db)
            self.assertIsNotNone(claim)

            claimed_job = db.get(ProcessingJob, claim.processing_job_id)
            self.assertEqual(claim.processing_execution_id, claimed_job.execution_id)
            claimed_job.status = "completed"
            claimed_job.completed_at = datetime.now(timezone.utc)
            db.commit()
            self.assertTrue(settle_batch_item(db, claim=claim))

            other_item_id = second_item.id if claim.item_id == first_item.id else first_item.id
            self.assertEqual(db.get(PatientBatchItem, claim.item_id).status, "completed")
            self.assertEqual(db.get(PatientBatchItem, other_item_id).status, "queued")
            self.assertEqual(db.get(PatientBatch, batch.id).status, "queued")

    def test_recoverable_failure_is_requeued_without_failing_other_patients(self):
        with Session(self.engine) as db:
            tenant, batch, items = self.create_batch(db, patient_count=2)
            first_item, _first_job = items[0]
            second_item, _second_job = items[1]
            claim = claim_batch_item(db)
            self.assertIsNotNone(claim)

            claimed_job = db.get(ProcessingJob, claim.processing_job_id)
            self.assertEqual(claim.processing_execution_id, claimed_job.execution_id)
            claimed_job.status = "failed"
            claimed_job.retry_count = 1
            claimed_job.failure_details = "Storage unavailable"
            claimed_job.completed_at = datetime.now(timezone.utc)
            db.commit()

            self.assertTrue(settle_batch_item(db, claim=claim))
            self.assertEqual(db.get(PatientBatchItem, claim.item_id).status, "queued")
            self.assertEqual(db.get(PatientBatchItem, claim.item_id).last_error_code, "storage_failure")
            self.assertEqual(db.get(ProcessingJob, claimed_job.id).status, "queued")
            other_item_id = second_item.id if claim.item_id == first_item.id else first_item.id
            self.assertEqual(db.get(PatientBatchItem, other_item_id).status, "queued")
            self.assertEqual(db.get(PatientBatch, batch.id).status, "queued")

    def test_permanent_failure_is_terminal_for_one_patient_only(self):
        with Session(self.engine) as db:
            _tenant, batch, items = self.create_batch(db, patient_count=2)
            first_item, first_job = items[0]
            second_item, second_job = items[1]

            first_claim = claim_batch_item(db)
            second_claim = claim_batch_item(db)
            self.assertEqual({first_claim.item_id, second_claim.item_id}, {first_item.id, second_item.id})

            failed_claim = next(c for c in (first_claim, second_claim) if c.item_id == first_item.id)
            other_claim = next(c for c in (first_claim, second_claim) if c.item_id != first_item.id)
            failed_job = db.get(ProcessingJob, failed_claim.processing_job_id)
            failed_job.status = "failed"
            failed_job.retry_count = 0
            failed_job.failure_details = "Provider quota exhausted"
            failed_job.completed_at = datetime.now(timezone.utc)
            db.commit()

            self.assertTrue(settle_batch_item(db, claim=failed_claim))
            self.assertEqual(db.get(PatientBatchItem, first_item.id).status, "failed")
            self.assertEqual(db.get(PatientBatchItem, first_item.id).last_error_code, "provider_quota_exhausted")
            self.assertEqual(db.get(PatientBatchItem, other_claim.item_id).status, "processing")
            self.assertEqual(db.get(PatientBatch, batch.id).status, "processing")
            self.assertEqual(db.get(ProcessingJob, other_claim.processing_job_id).status, "running")

    def test_expired_lease_requeues_a_crashed_worker_attempt(self):
        with Session(self.engine) as db:
            _tenant, batch, items = self.create_batch(db)
            item, job = items[0]
            first_claim = claim_batch_item(db)
            self.assertIsNotNone(first_claim)

            item.locked_at = datetime.now(timezone.utc) - timedelta(
                seconds=2 * 60 * 60
            )
            db.commit()

            # Recovery records the lost attempt and requeues it; a subsequent
            # poll receives a new lease and a fresh execution UUID.
            self.assertIsNone(claim_batch_item(db))
            recovered_item = db.get(PatientBatchItem, item.id)
            recovered_job = db.get(ProcessingJob, job.id)
            self.assertEqual(recovered_item.status, "queued")
            self.assertEqual(recovered_job.status, "queued")
            self.assertEqual(recovered_job.retry_count, 1)
            self.assertIsNone(recovered_item.lease_token)
            recovered_item.next_attempt_at = datetime.now(timezone.utc) - timedelta(seconds=1)
            db.commit()

            second_claim = claim_batch_item(db)
            self.assertIsNotNone(second_claim)
            self.assertEqual(second_claim.item_id, item.id)
            self.assertNotEqual(first_claim.lease_token, second_claim.lease_token)
            self.assertEqual(db.get(PatientBatchItem, item.id).attempt_count, 2)

    def test_attempt_ceiling_marks_only_the_exhausted_patient_failed(self):
        with Session(self.engine) as db:
            _tenant, batch, items = self.create_batch(db, patient_count=2)
            item, job = items[0]
            item.attempt_count = 3
            job.max_retries = 4
            db.commit()

            claim = claim_batch_item(db)
            self.assertIsNotNone(claim)
            self.assertEqual(db.get(PatientBatchItem, item.id).attempt_count, 4)

            claimed_job = db.get(ProcessingJob, claim.processing_job_id)
            claimed_job.status = "failed"
            claimed_job.retry_count = 4
            claimed_job.failure_details = "Storage unavailable"
            claimed_job.completed_at = datetime.now(timezone.utc)
            db.commit()

            self.assertTrue(settle_batch_item(db, claim=claim))
            self.assertEqual(db.get(PatientBatchItem, item.id).status, "failed")
            other_item = items[1][0]
            self.assertEqual(db.get(PatientBatchItem, other_item.id).status, "queued")
            self.assertEqual(db.get(PatientBatch, batch.id).status, "queued")

    def test_worker_recovers_after_transient_queue_poll_failure(self):
        stop = Event()
        calls = 0

        def claim_once_then_stop(_db):
            nonlocal calls
            calls += 1
            if calls == 1:
                raise RuntimeError("temporary database outage")
            stop.set()
            return None

        session_context = MagicMock()
        session_context.__enter__.return_value = MagicMock()
        session_context.__exit__.return_value = None

        with (
            patch.object(batch_processing_worker, "SessionLocal", return_value=session_context),
            patch.object(batch_processing_worker, "claim_batch_item", side_effect=claim_once_then_stop),
            patch.object(batch_processing_worker.settings, "BATCH_PROCESSING_MAX_CONCURRENCY", 1),
            patch.object(batch_processing_worker.settings, "BATCH_PROCESSING_WORKER_POLL_SECONDS", 0.001),
        ):
            batch_processing_worker.run_worker(stop)

        self.assertEqual(calls, 2)

    def test_refresh_batch_status_aggregates_terminal_items(self):
        with Session(self.engine) as db:
            tenant, batch, items = self.create_batch(db, patient_count=2)
            items[0][0].status = "completed"
            items[1][0].status = "failed"
            db.commit()
            status = refresh_batch_status(db, batch_id=batch.id, tenant_id=tenant.id)
            db.commit()
            self.assertEqual(status, "partially_failed")
            self.assertEqual(db.get(PatientBatch, batch.id).status, "partially_failed")


if __name__ == "__main__":
    unittest.main()
