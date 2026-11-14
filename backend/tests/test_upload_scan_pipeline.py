from __future__ import annotations

import socket
import struct
import threading
import time
import unittest
from types import SimpleNamespace
from unittest.mock import patch
from uuid import uuid4

from sqlalchemy import create_engine, event, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool
from fastapi import HTTPException
from starlette.requests import Request

from app.core.config import settings
from app.db.base import Base
from app.models import AuditEvent, Encounter, Patient, Tenant, TenantMembership, UploadObject, UploadScanJob, User
from app.services.malware_scanner import MalwareDetected, ScannerUnavailable, scan_bytes
from app.services.upload_scan_jobs import (
    claim_scan_job, enqueue_upload_scan, finish_scan_job, maintain_scan_lease,
    renew_scan_job_lease,
)
from app.services.ai.repository import _get_upload
from app.api import uploads as uploads_api
from app.api.uploads import complete_upload, list_encounter_uploads, retry_upload_scan


class UploadScanPipelineTests(unittest.TestCase):
    def setUp(self):
        self.engine = create_engine(
            "sqlite:///:memory:",
            connect_args={"check_same_thread": False},
            poolclass=StaticPool,
        )

        @event.listens_for(self.engine, "connect")
        def enable_fk(connection, _):
            connection.execute("PRAGMA foreign_keys=ON")

        Base.metadata.create_all(self.engine)
        with Session(self.engine) as db:
            self.user = User(email=f"{uuid4()}@example.invalid", status="active")
            self.tenant = Tenant(name="Test tenant", status="active")
            self.tenant.memberships.append(TenantMembership(user=self.user, role="medical_staff", status="active"))
            db.add(self.tenant)
            db.flush()
            self.upload = UploadObject(
                tenant_id=self.tenant.id, uploaded_by_user_id=self.user.id,
                storage_key=f"asset-{uuid4()}", content_type="application/pdf",
                expected_bytes=10, checksum_sha256="a" * 44, status="quarantined",
            )
            db.add(self.upload)
            db.flush()
            enqueue_upload_scan(db, upload_id=self.upload.id, tenant_id=self.tenant.id)
            db.commit()
            self.tenant_id, self.upload_id, self.user_id = self.tenant.id, self.upload.id, self.user.id

    def tearDown(self):
        Base.metadata.drop_all(self.engine)
        self.engine.dispose()

    def _run_result(self, result, error=None):
        with Session(self.engine) as db:
            job = db.scalar(select(UploadScanJob).where(UploadScanJob.upload_id == self.upload_id))
            job.status, job.attempt_count = "running", 1
            job.lease_token = uuid4()
            db.commit()
            job_id, token = job.id, job.lease_token
        with Session(self.engine) as db:
            return finish_scan_job(db, job_id=job_id, token=token, result=result, error_code=error)

    def _make_pending(self):
        with Session(self.engine) as db:
            upload = db.get(UploadObject, self.upload_id)
            upload.status = "pending_upload"
            upload.storage_key = f"asset-{uuid4()}"
            db.delete(db.scalar(select(UploadScanJob).where(UploadScanJob.upload_id == upload.id)))
            db.commit()

    def test_clean_result_clears_upload_and_audits_transition(self):
        self.assertTrue(self._run_result("clean"))
        with Session(self.engine) as db:
            upload = db.get(UploadObject, self.upload_id)
            self.assertEqual(upload.status, "clean")
            self.assertIsNotNone(db.scalar(select(AuditEvent).where(
                AuditEvent.action == "upload.malware_scan", AuditEvent.new_status == "clean")))

    def test_infected_result_rejects_upload(self):
        self._run_result("rejected")
        with Session(self.engine) as db:
            self.assertEqual(db.get(UploadObject, self.upload_id).status, "rejected")

    def test_scanner_failure_keeps_upload_quarantined_and_queues_retry(self):
        self._run_result("retry", "scanner_unavailable")
        with Session(self.engine) as db:
            job = db.scalar(select(UploadScanJob).where(UploadScanJob.upload_id == self.upload_id))
            self.assertEqual(job.status, "queued")
            self.assertEqual(db.get(UploadObject, self.upload_id).status, "quarantined")

    def test_exhausted_attempts_fail_job_but_keep_upload_quarantined(self):
        with Session(self.engine) as db:
            job = db.scalar(select(UploadScanJob).where(UploadScanJob.upload_id == self.upload_id))
            job.status, job.attempt_count, job.max_attempts, job.lease_token = "running", 1, 1, uuid4()
            job_id, token = job.id, job.lease_token
            db.commit()
        with Session(self.engine) as db:
            finish_scan_job(db, job_id=job_id, token=token, result="retry", error_code="scanner_timeout")
        with Session(self.engine) as db:
            job = db.scalar(select(UploadScanJob).where(UploadScanJob.upload_id == self.upload_id))
            self.assertEqual(job.status, "failed")
            self.assertEqual(db.get(UploadObject, self.upload_id).status, "quarantined")

    def test_expired_final_worker_lease_fails_closed(self):
        from datetime import datetime, timedelta, timezone

        with Session(self.engine) as db:
            job = db.scalar(select(UploadScanJob).where(UploadScanJob.upload_id == self.upload_id))
            job.status, job.attempt_count, job.max_attempts = "running", 8, 8
            job.locked_at = datetime.now(timezone.utc) - timedelta(seconds=settings.MALWARE_SCAN_LEASE_SECONDS + 10)
            db.commit()
            self.assertIsNone(claim_scan_job(db))
            self.assertEqual(job.status, "failed")
            self.assertEqual(db.get(UploadObject, self.upload_id).status, "quarantined")

    def test_duplicate_enqueue_is_idempotent(self):
        with Session(self.engine) as db:
            first = enqueue_upload_scan(db, upload_id=self.upload_id, tenant_id=self.tenant_id)
            second = enqueue_upload_scan(db, upload_id=self.upload_id, tenant_id=self.tenant_id)
            self.assertEqual(first.id, second.id)
            self.assertEqual(db.scalar(select(UploadScanJob).where(UploadScanJob.upload_id == self.upload_id)).id, first.id)

    def test_encounter_upload_list_exposes_tenant_scoped_scan_job_state(self):
        with Session(self.engine) as db:
            patient = Patient(
                tenant_id=self.tenant_id, owner_user_id=self.user_id,
                patient_code=f"PT-{uuid4().hex[:10]}", name="Synthetic Patient", phone="+919876543210",
            )
            db.add(patient)
            db.flush()
            encounter = Encounter(
                tenant_id=self.tenant_id, patient_id=patient.id,
                encounter_number=f"ENC-{uuid4().hex[:8]}", created_by_user_id=self.user_id,
            )
            db.add(encounter)
            db.flush()
            upload = db.get(UploadObject, self.upload_id)
            upload.encounter_id = encounter.id
            db.commit()

            rows = list_encounter_uploads(
                self.tenant_id, encounter.id,
                SimpleNamespace(user=SimpleNamespace(id=self.user_id)), db,
            )
            self.assertEqual(len(rows), 1)
            self.assertEqual(rows[0].status, "quarantined")
            self.assertEqual(rows[0].scan_job_status, "queued")
            self.assertEqual(rows[0].scan_attempt_count, 0)
            self.assertEqual(rows[0].scan_max_attempts, 8)

    def test_upload_completion_marks_ready_without_scan_when_scanning_disabled(self):
        self._make_pending()
        with Session(self.engine) as db:
            request = Request({"type": "http", "headers": [], "method": "POST", "path": "/"})
            identity = SimpleNamespace(user=SimpleNamespace(id=self.user_id))
            storage = SimpleNamespace(read_private_object=lambda *_: b"safe-content")
            with patch("app.api.uploads.CloudinaryUploadStorage", return_value=storage) as constructor:
                constructor.validate = lambda *_: None
                response = complete_upload(self.tenant_id, self.upload_id, request, None, identity, db)
            self.assertEqual(response.status, "ready")
            self.assertIsNone(db.scalar(select(UploadScanJob).where(UploadScanJob.upload_id == self.upload_id)))
        with Session(self.engine) as fresh_db:
            persisted = fresh_db.get(UploadObject, self.upload_id)
            self.assertEqual(persisted.status, "ready")
            self.assertIsNotNone(fresh_db.scalar(select(AuditEvent).where(
                AuditEvent.action == "upload.ready",
                AuditEvent.resource_id == self.upload_id,
            )))

    def test_upload_completion_quarantines_and_enqueues_when_scanning_enabled(self):
        self._make_pending()
        with Session(self.engine) as db:
            request = Request({"type": "http", "headers": [], "method": "POST", "path": "/"})
            identity = SimpleNamespace(user=SimpleNamespace(id=self.user_id))
            storage = SimpleNamespace(read_private_object=lambda *_: b"safe-content")
            with patch("app.api.uploads.CloudinaryUploadStorage", return_value=storage) as constructor, \
                 patch.object(settings, "MALWARE_SCANNING_ENABLED", True):
                constructor.validate = lambda *_: None
                response = complete_upload(self.tenant_id, self.upload_id, request, None, identity, db)
            self.assertEqual(response.status, "quarantined")
            self.assertEqual(db.scalar(select(UploadScanJob).where(UploadScanJob.upload_id == self.upload_id)).status, "queued")

    def test_completed_upload_is_returned_by_tenant_scoped_listing(self):
        self._make_pending()
        with Session(self.engine) as db:
            patient = Patient(
                tenant_id=self.tenant_id, owner_user_id=self.user_id,
                patient_code=f"PT-{uuid4().hex[:10]}", name="Synthetic Patient", phone="+919876543210",
            )
            db.add(patient)
            db.flush()
            encounter = Encounter(
                tenant_id=self.tenant_id, patient_id=patient.id,
                encounter_number=f"ENC-{uuid4().hex[:8]}", created_by_user_id=self.user_id,
            )
            db.add(encounter)
            db.flush()
            upload = db.get(UploadObject, self.upload_id)
            upload.encounter_id = encounter.id
            db.commit()
            request = Request({"type": "http", "headers": [], "method": "POST", "path": "/"})
            identity = SimpleNamespace(user=SimpleNamespace(id=self.user_id))
            storage = SimpleNamespace(read_private_object=lambda *_: b"safe-content")
            with patch("app.api.uploads.CloudinaryUploadStorage", return_value=storage) as constructor:
                constructor.validate = lambda *_: None
                complete_upload(self.tenant_id, self.upload_id, request, None, identity, db)
            rows = list_encounter_uploads(self.tenant_id, encounter.id, identity, db)
            self.assertEqual(len(rows), 1)
            self.assertEqual(rows[0].upload_id, self.upload_id)
            self.assertEqual(rows[0].status, "ready")
            self.assertTrue(rows[0].processing_eligible)

    def test_ready_upload_is_not_processing_eligible_when_scanning_is_enabled(self):
        self._make_pending()
        with Session(self.engine) as db:
            patient = Patient(
                tenant_id=self.tenant_id, owner_user_id=self.user_id,
                patient_code=f"PT-{uuid4().hex[:10]}", name="Synthetic Patient", phone="+919876543210",
            )
            db.add(patient)
            db.flush()
            encounter = Encounter(
                tenant_id=self.tenant_id, patient_id=patient.id,
                encounter_number=f"ENC-{uuid4().hex[:8]}", created_by_user_id=self.user_id,
            )
            db.add(encounter)
            db.flush()
            upload = db.get(UploadObject, self.upload_id)
            upload.encounter_id = encounter.id
            upload.status = "ready"
            db.commit()

            with patch.object(settings, "MALWARE_SCANNING_ENABLED", True):
                rows = list_encounter_uploads(
                    self.tenant_id, encounter.id,
                    SimpleNamespace(user=SimpleNamespace(id=self.user_id)), db,
                )

            self.assertEqual(len(rows), 1)
            self.assertEqual(rows[0].status, "ready")
            self.assertFalse(rows[0].processing_eligible)

    def test_completion_is_tenant_scoped_and_rejects_non_pending_uploads(self):
        self._make_pending()
        with Session(self.engine) as db:
            other_tenant = Tenant(name="Other tenant", status="active")
            db.add(other_tenant)
            db.commit()
            request = Request({"type": "http", "headers": [], "method": "POST", "path": "/"})
            identity = SimpleNamespace(user=SimpleNamespace(id=self.user_id))
            with self.assertRaises(HTTPException) as denied:
                complete_upload(other_tenant.id, self.upload_id, request, None, identity, db)
            self.assertEqual(denied.exception.status_code, 404)
            self.assertEqual(db.get(UploadObject, self.upload_id).status, "pending_upload")

            upload = db.get(UploadObject, self.upload_id)
            upload.status = "clean"
            db.commit()
            with self.assertRaises(HTTPException) as invalid:
                complete_upload(self.tenant_id, self.upload_id, request, None, identity, db)
            self.assertEqual(invalid.exception.status_code, 409)
            self.assertEqual(db.get(UploadObject, self.upload_id).status, "clean")

    def test_database_constraint_matches_ready_lifecycle_and_rejects_unknown_status(self):
        with Session(self.engine) as db:
            upload = db.get(UploadObject, self.upload_id)
            upload.status = "not_a_status"
            with self.assertRaises(IntegrityError):
                db.commit()
            db.rollback()
            self.assertEqual(db.get(UploadObject, self.upload_id).status, "quarantined")

    def test_failed_completion_rolls_back_and_leaves_session_usable(self):
        self._make_pending()
        original_record_event = uploads_api.record_event

        def fail_after_audit(*args, **kwargs):
            event = original_record_event(*args, **kwargs)
            event.actor_type = "invalid"
            return event

        with Session(self.engine) as db:
            request = Request({"type": "http", "headers": [], "method": "POST", "path": "/"})
            identity = SimpleNamespace(user=SimpleNamespace(id=self.user_id))
            storage = SimpleNamespace(read_private_object=lambda *_: b"safe-content")
            with patch("app.api.uploads.CloudinaryUploadStorage", return_value=storage), \
                 patch("app.api.uploads.record_event", side_effect=fail_after_audit):
                with self.assertRaises(HTTPException) as caught:
                    complete_upload(self.tenant_id, self.upload_id, request, None, identity, db)
            self.assertEqual(caught.exception.status_code, 503)
            self.assertEqual(db.get(UploadObject, self.upload_id).status, "pending_upload")
        with Session(self.engine) as fresh_db:
            self.assertEqual(fresh_db.get(UploadObject, self.upload_id).status, "pending_upload")

    def test_stale_lease_cannot_finalize_job(self):
        with Session(self.engine) as db:
            job = db.scalar(select(UploadScanJob).where(UploadScanJob.upload_id == self.upload_id))
            job.status, job.lease_token = "running", uuid4()
            db.commit()
            self.assertFalse(finish_scan_job(db, job_id=job.id, token=uuid4(), result="clean"))
        with Session(self.engine) as db:
            self.assertEqual(db.get(UploadObject, self.upload_id).status, "quarantined")

    def test_database_rejects_mismatched_tenant_upload_reference(self):
        with Session(self.engine) as db:
            other_tenant = Tenant(name="Other tenant", status="active")
            db.add(other_tenant)
            db.commit()
            db.add(UploadScanJob(
                tenant_id=other_tenant.id,
                upload_id=self.upload_id,
                status="queued",
            ))
            with self.assertRaises(IntegrityError):
                db.commit()
            db.rollback()

    def test_duplicate_worker_claims_are_excluded(self):
        with Session(self.engine) as first_db:
            first_claim = claim_scan_job(first_db)
            self.assertIsNotNone(first_claim)
        with Session(self.engine) as second_db:
            self.assertIsNone(claim_scan_job(second_db))

    def test_lease_renewal_keeps_long_scan_owned_and_fences_stale_tokens(self):
        import time

        with patch.object(settings, "MALWARE_SCAN_LEASE_SECONDS", 1):
            with Session(self.engine) as db:
                claim = claim_scan_job(db)
            job_id, tenant_id, token = claim
            time.sleep(0.6)
            with Session(self.engine) as db:
                self.assertTrue(renew_scan_job_lease(db, job_id=job_id, tenant_id=tenant_id, token=token))
            time.sleep(0.6)
            with Session(self.engine) as db:
                self.assertIsNone(claim_scan_job(db))
                self.assertFalse(renew_scan_job_lease(db, job_id=job_id, tenant_id=tenant_id, token=uuid4()))
                self.assertTrue(finish_scan_job(db, job_id=job_id, token=token, result="clean"))

    def test_heartbeat_keeps_long_running_job_from_being_reclaimed(self):
        stop, lost = threading.Event(), threading.Event()
        with patch.object(settings, "MALWARE_SCAN_LEASE_SECONDS", 0.6):
            with Session(self.engine) as db:
                claim = claim_scan_job(db)
            job_id, tenant_id, token = claim
            heartbeat = threading.Thread(
                target=maintain_scan_lease,
                args=(lambda: Session(self.engine),),
                kwargs={"job_id": job_id, "tenant_id": tenant_id, "token": token, "stop": stop, "lost": lost},
            )
            heartbeat.start()
            time.sleep(1.0)
            stop.set()
            heartbeat.join(timeout=2)
            self.assertFalse(heartbeat.is_alive())
            self.assertFalse(lost.is_set())
            with Session(self.engine) as db:
                self.assertIsNone(claim_scan_job(db))

    def test_expired_lease_can_be_reclaimed_with_new_fencing_token(self):
        from datetime import datetime, timedelta, timezone

        with patch.object(settings, "MALWARE_SCAN_LEASE_SECONDS", 1):
            with Session(self.engine) as db:
                job = db.scalar(select(UploadScanJob).where(UploadScanJob.upload_id == self.upload_id))
                job.status, job.attempt_count, job.max_attempts = "running", 1, 8
                job.lease_token = uuid4()
                old_token = job.lease_token
                job.locked_at = datetime.now(timezone.utc) - timedelta(seconds=3)
                db.commit()
                claim = claim_scan_job(db)
                self.assertIsNotNone(claim)
                self.assertNotEqual(claim[2], old_token)
                self.assertFalse(renew_scan_job_lease(db, job_id=claim[0], tenant_id=claim[1], token=old_token))

    def test_authorized_retry_requeues_only_quarantined_tenant_upload(self):
        scope = {"type": "http", "headers": [], "method": "POST", "path": "/"}
        request = Request(scope)
        identity = SimpleNamespace(user=SimpleNamespace(id=self.user_id))
        with Session(self.engine) as db:
            job = db.scalar(select(UploadScanJob).where(UploadScanJob.upload_id == self.upload_id))
            job.status, job.finished_at, job.attempt_count = "failed", None, 3
            db.commit()
            with self.assertRaises(HTTPException) as caught:
                retry_upload_scan(uuid4(), self.upload_id, request, None, identity, db)
            self.assertEqual(caught.exception.status_code, 404)
            with patch.object(settings, "MALWARE_SCANNING_ENABLED", True):
                response = retry_upload_scan(self.tenant_id, self.upload_id, request, None, identity, db)
            self.assertEqual(response.status, "quarantined")
            self.assertEqual(job.status, "queued")
            self.assertEqual(job.attempt_count, 0)

    def test_tenant_scoped_worker_lookup_and_ai_gate(self):
        with Session(self.engine) as db:
            self.assertIsNone(_get_upload(db, tenant_id=uuid4(), upload_id=self.upload_id))
            self.assertIsNone(_get_upload(db, tenant_id=self.tenant_id, upload_id=self.upload_id))

    def test_clamd_protocol_clean_and_infected(self):
        for reply, expected in ((b"stream: OK\0", "clean"), (b"stream: Eicar FOUND\0", "infected")):
            listener = socket.socket()
            listener.bind(("127.0.0.1", 0))
            listener.listen(1)
            port = listener.getsockname()[1]

            def serve():
                conn, _ = listener.accept()
                with conn:
                    self.assertEqual(conn.recv(10), b"zINSTREAM\0")
                    while True:
                        header = conn.recv(4)
                        if len(header) != 4:
                            break
                        length = struct.unpack("!I", header)[0]
                        if length == 0:
                            break
                        remaining = length
                        while remaining:
                            part = conn.recv(remaining)
                            remaining -= len(part)
                    conn.sendall(reply)
                listener.close()

            thread = threading.Thread(target=serve)
            thread.start()
            with patch.object(settings, "MALWARE_SCANNER_HOST", "127.0.0.1"), patch.object(settings, "MALWARE_SCANNER_PORT", port):
                if expected == "clean":
                    scan_bytes(b"sample")
                else:
                    with self.assertRaises(MalwareDetected):
                        scan_bytes(b"sample")
            thread.join(timeout=2)
            self.assertFalse(thread.is_alive())

    def test_clamd_errors_fail_closed(self):
        with patch.object(settings, "MALWARE_SCANNER_HOST", ""):
            with self.assertRaises(ScannerUnavailable):
                scan_bytes(b"sample")
        with socket.socket() as listener:
            listener.bind(("127.0.0.1", 0))
            closed_port = listener.getsockname()[1]
        with patch.object(settings, "MALWARE_SCANNER_HOST", "127.0.0.1"), patch.object(settings, "MALWARE_SCANNER_PORT", closed_port):
            with self.assertRaises(ScannerUnavailable):
                scan_bytes(b"sample")

    def test_clamd_response_timeout_fails_closed(self):
        listener = socket.socket()
        listener.bind(("127.0.0.1", 0))
        listener.listen(1)
        port = listener.getsockname()[1]

        def accept_without_result():
            conn, _ = listener.accept()
            with conn:
                conn.recv(4096)
                time.sleep(0.15)
            listener.close()

        thread = threading.Thread(target=accept_without_result, daemon=True)
        thread.start()
        with patch.object(settings, "MALWARE_SCANNER_HOST", "127.0.0.1"), \
             patch.object(settings, "MALWARE_SCANNER_PORT", port), \
             patch.object(settings, "MALWARE_SCANNER_TIMEOUT_SECONDS", 0.05):
            with self.assertRaises(ScannerUnavailable):
                scan_bytes(b"sample")
        thread.join(timeout=1)
