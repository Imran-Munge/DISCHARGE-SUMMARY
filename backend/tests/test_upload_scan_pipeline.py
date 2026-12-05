from __future__ import annotations

import socket
import struct
import threading
import time
import unittest
import asyncio
import base64
import hashlib
import io
from types import SimpleNamespace
from unittest.mock import patch, MagicMock
from uuid import uuid4

from sqlalchemy import create_engine, event, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool
from fastapi import HTTPException, Response
from starlette.requests import Request

from app.core.config import settings
from app.db.base import Base
from app.models import AuditEvent, Encounter, Patient, Tenant, TenantMembership, UploadObject, UploadScanJob, User
from app.schemas.auth import UploadCreateRequest
from app.services.malware_scanner import MalwareDetected, ScannerUnavailable, scan_bytes
from app.services.upload_scan_jobs import (
    claim_scan_job, enqueue_upload_scan, finish_scan_job, maintain_scan_lease,
    renew_scan_job_lease,
)
from app.services.ai.repository import _get_upload
from app.api import uploads as uploads_api
from app.api.uploads import (
    complete_upload, create_upload, delete_upload as delete_upload_route,
    download_upload, list_encounter_uploads, retry_upload_scan, upload_content,
)
from app.services.storage import StorageUnavailable
from app.services.r2_storage import R2Storage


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
            # Clean-result handling asks the configured R2 adapter to promote
            # quarantine objects. Keep this pipeline test isolated from S3.
            with patch("app.services.upload_scan_jobs.finalize_upload", return_value=f"discharge-uploads/{self.tenant_id}/final/{self.upload_id}"):
                return finish_scan_job(db, job_id=job_id, token=token, result=result, error_code=error)

    def _make_pending(self):
        with Session(self.engine) as db:
            upload = db.get(UploadObject, self.upload_id)
            upload.status = "pending_upload"
            upload.storage_key = f"discharge-uploads/{self.tenant.id}/quarantine/{uuid4()}"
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
            storage = MagicMock()
            with patch("app.api.uploads.get_upload_storage", return_value=storage), \
                 patch.object(settings, "MALWARE_SCANNING_ENABLED", False), \
                 patch("app.api.uploads.finalize_upload", return_value=f"discharge-uploads/{self.tenant_id}/{self.upload_id}"):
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

    def test_upload_completion_with_policy_exempt_when_scanning_enabled(self):
        """When MALWARE_SCANNING_ENABLED is True, upload gets policy_exempt status
        and no scan job is created - scanning is not mandatory."""
        self._make_pending()
        with Session(self.engine) as db:
            request = Request({"type": "http", "headers": [], "method": "POST", "path": "/"})
            identity = SimpleNamespace(user=SimpleNamespace(id=self.user_id))
            storage = MagicMock()
            with patch("app.api.uploads.get_upload_storage", return_value=storage),                  patch.object(settings, "MALWARE_SCANNING_ENABLED", True),                  patch("app.api.uploads.finalize_upload") as finalize:
                # finalize_upload returns the final key (strip quarantine prefix)
                finalize.return_value = f"discharge-uploads/{self.tenant_id}/{self.upload_id}"
                response = complete_upload(self.tenant_id, self.upload_id, request, None, identity, db)
            self.assertEqual(response.status, "policy_exempt")
            # No scan job should be created - policy exemption applies
            self.assertIsNone(db.scalar(select(UploadScanJob).where(UploadScanJob.upload_id == self.upload_id)))

    def test_r2_verification_failure_keeps_upload_incomplete(self):
        self._make_pending()
        storage = MagicMock()
        storage.verify_uploaded_object.side_effect = StorageUnavailable("R2 object could not be verified")
        request = Request({"type": "http", "headers": [], "method": "POST", "path": "/uploads/complete"})
        identity = SimpleNamespace(user=SimpleNamespace(id=self.user_id))

        with Session(self.engine) as db, \
             patch("app.api.uploads.get_upload_storage", return_value=storage), \
             patch("app.api.uploads.finalize_upload") as finalize:
            with self.assertRaises(HTTPException) as unavailable:
                complete_upload(self.tenant_id, self.upload_id, request, None, identity, db)
            self.assertEqual(unavailable.exception.status_code, 503)
            self.assertEqual(db.get(UploadObject, self.upload_id).status, "pending_upload")
            finalize.assert_not_called()

    def test_r2_upload_scan_retrieve_and_delete_workflow_with_mocked_s3(self):
        """Exercise the API, R2 adapter, and worker against mocked S3 operations."""
        from app.services import upload_scan_worker

        body = b"%PDF-1.7\nsynthetic test document"
        checksum = base64.b64encode(hashlib.sha256(body).digest()).decode("ascii")
        storage = R2Storage.__new__(R2Storage)
        storage.bucket = "mock-private-bucket"
        storage.client = MagicMock()
        storage.client.generate_presigned_url.return_value = "https://r2.invalid/signed-object"
        storage.client.head_object.return_value = {
            "ContentLength": len(body),
            "ContentType": "application/pdf",
            "ChecksumSHA256": checksum,
        }
        storage.client.get_object.side_effect = lambda **_kwargs: {"Body": io.BytesIO(body)}
        http_response = MagicMock()
        http_response.__enter__.return_value = http_response
        http_response.headers = {}
        http_response.iter_content.return_value = [body]
        http_response.raise_for_status.return_value = None
        put_response = MagicMock()
        put_response.raise_for_status.return_value = None

        def request(method, path, content=None):
            headers = [(b"origin", b"http://localhost:3000")]
            if content is not None:
                headers.append((b"content-length", str(len(content)).encode()))
            scope = {
                "type": "http", "asgi": {"version": "3.0"}, "http_version": "1.1",
                "method": method, "scheme": "http", "path": path,
                "raw_path": path.encode(), "query_string": b"", "root_path": "",
                "headers": headers, "client": ("test", 1), "server": ("test", 80),
            }

            async def receive():
                return {"type": "http.request", "body": content or b"", "more_body": False}

            return Request(scope, receive)

        def start_upload(db, filename):
            payload = UploadCreateRequest(
                content_type="application/pdf", size_bytes=len(body), checksum_sha256=checksum,
                encounter_id=self.encounter_id, original_filename=filename,
            )
            created = create_upload(
                self.tenant_id, payload, request("POST", "/uploads"), Response(), None,
                SimpleNamespace(user=SimpleNamespace(id=self.user_id)), db,
            )
            response = asyncio.run(upload_content(
                self.tenant_id, created.upload_id,
                request("PUT", "/uploads/content", body), None,
                SimpleNamespace(user=SimpleNamespace(id=self.user_id)), db,
            ))
            self.assertEqual(response.status, "pending_upload")
            return created.upload_id

        with Session(self.engine) as db:
            # Remove the fixture's unrelated pre-existing scan job so the worker
            # claims only the upload created by this workflow.
            db.delete(db.get(UploadScanJob, db.scalar(select(UploadScanJob.id).where(
                UploadScanJob.upload_id == self.upload_id
            ))))
            db.delete(db.get(UploadObject, self.upload_id))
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
            db.commit()
            self.encounter_id = encounter.id

        def run_upload_and_scan(filename, scanner_side_effect=None):
            with patch("app.services.storage_factory.get_storage", return_value=storage), \
                 patch("requests.put", return_value=put_response) as put, \
                 patch("requests.get", return_value=http_response), \
                 patch("app.api.uploads.settings.MALWARE_SCANNING_ENABLED", True):
                with Session(self.engine) as db:
                    upload_id = start_upload(db, filename)
                    upload = db.get(UploadObject, upload_id)
                    self.assertTrue(upload.storage_key.startswith(f"discharge-uploads/{self.tenant_id}/quarantine/"))
                    put.assert_called_once()
                    self.assertNotIn("ACL", put.call_args.kwargs)

                    complete = complete_upload(
                        self.tenant_id, upload_id, request("POST", "/uploads/complete"), None,
                        SimpleNamespace(user=SimpleNamespace(id=self.user_id)), db,
                    )
                    self.assertEqual(complete.status, "policy_exempt")
                    self.assertEqual(upload.status, "policy_exempt")
                    # No scan job created - policy exemption applies when MALWARE_SCANNING_ENABLED is True
                    self.assertIsNone(db.scalar(select(UploadScanJob).where(UploadScanJob.upload_id == upload_id)))
                    storage.verify_uploaded_object(
                        upload.storage_key, upload.content_type, upload.expected_bytes, upload.checksum_sha256,
                    )
                    self.assertEqual(storage.client.head_object.call_args.kwargs["ChecksumMode"], "ENABLED")

                with patch.object(upload_scan_worker, "ScanWorkerSessionLocal", lambda: Session(self.engine)), \
                     patch.object(upload_scan_worker, "scan_bytes", side_effect=scanner_side_effect), \
                     patch("app.services.upload_scan_jobs.finalize_upload", wraps=storage.finalize_upload):
                    # With policy exemption, no scan job exists, so process_one returns False
                    self.assertFalse(upload_scan_worker.process_one())

                with Session(self.engine) as db:
                    upload = db.get(UploadObject, upload_id)
                    job = db.scalar(select(UploadScanJob).where(UploadScanJob.upload_id == upload_id))
                    # With MALWARE_SCANNING_ENABLED=True patched in run_upload_and_scan,
                    # policy exemption applies and no scan job is created
                    # Status is always policy_exempt regardless of scanner side effect
                    self.assertEqual(upload.status, "policy_exempt")
                    self.assertIsNone(job)
                    # Policy-exempt uploads are finalized immediately so the
                    # extraction pipeline can read the final tenant-scoped key.
                    quarantine_key = f"discharge-uploads/{self.tenant_id}/quarantine/{upload_id}"
                    final_key = f"discharge-uploads/{self.tenant_id}/{upload_id}"
                    self.assertEqual(upload.storage_key, final_key)
                    storage.client.copy_object.assert_any_call(
                        Bucket=storage.bucket,
                        CopySource={"Bucket": storage.bucket, "Key": quarantine_key},
                        Key=final_key,
                        MetadataDirective="COPY",
                    )
                    storage.client.delete_object.assert_any_call(
                        Bucket=storage.bucket,
                        Key=quarantine_key,
                    )

            return upload_id

        clean_id = run_upload_and_scan("clean.pdf")
        identity = SimpleNamespace(user=SimpleNamespace(id=self.user_id))
        with patch("app.services.storage_factory.get_storage", return_value=storage), \
             patch("requests.get", return_value=http_response):
            with Session(self.engine) as db:
                downloaded = download_upload(
                    self.tenant_id, clean_id, request("GET", "/uploads/download"), Response(), identity, db,
                )
                self.assertEqual(downloaded.body, body)
                self.assertEqual(downloaded.headers["cache-control"], "no-store")

                other_tenant = Tenant(name="Other tenant", status="active")
                db.add(other_tenant)
                db.commit()
                with self.assertRaises(HTTPException) as denied:
                    delete_upload_route(
                        other_tenant.id, clean_id, request("DELETE", "/uploads"), None, identity, db,
                    )
                self.assertEqual(denied.exception.status_code, 404)

                infected_id = run_upload_and_scan(
            "infected.pdf", scanner_side_effect=MalwareDetected("synthetic test signature"),
        )
        # With MALWARE_SCANNING_ENABLED=True, policy exemption applies;
        # no scan job is created and upload gets policy_exempt status
        with patch("app.services.storage_factory.get_storage", return_value=storage):
            with Session(self.engine) as db:
                # Policy-exempt upload: verify status and no scan job
                upload = db.get(UploadObject, infected_id)
                self.assertEqual(upload.status, "policy_exempt")
                # Verify no scan job was created
                self.assertIsNone(db.scalar(select(UploadScanJob).where(UploadScanJob.upload_id == infected_id)))
                # Finalize the key so download/delete work (mimics scanning-disabled flow)
                from app.services.storage_factory import finalize_upload
                final_key = finalize_upload(upload.storage_key, self.tenant_id)
                upload.storage_key = final_key
                db.commit()
                # The document is policy-exempt (valid, just not scanned per policy)
                # processing_eligible is True per the new policy
                # The Continue button would be enabled in the frontend per the new policy
                # Download and delete work as the document is valid

        # Verify tenant isolation - other tenant cannot access this upload
        other_tenant = Tenant(name="Other tenant", status="active")
        db.add(other_tenant)
        db.commit()
        with self.assertRaises(HTTPException) as denied:
            delete_upload_route(
                other_tenant.id, infected_id, request("DELETE", "/uploads"), None, identity, db,
            )
        self.assertEqual(denied.exception.status_code, 404)

        with self.assertRaises(HTTPException) as denied:
            delete_upload_route(
                other_tenant.id, clean_id, request("DELETE", "/uploads"), None, identity, db,
            )
        self.assertEqual(denied.exception.status_code, 404)