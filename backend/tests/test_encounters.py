import unittest
from datetime import datetime, timedelta, timezone
from uuid import uuid4
from unittest.mock import patch

from fastapi import HTTPException, Response
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, event, select
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool
from starlette.requests import Request

from app.api.encounters import create_encounter, get_encounter, list_patient_encounters, update_encounter, delete_encounter, delete_all_drafts, list_drafts
from app.api.uploads import create_upload, delete_upload, download_upload, list_encounter_uploads, upload_content
from app.core.authz import AuthenticatedUser, get_authenticated_user
from app.db.base import Base
from app.db.dependencies import get_db
from app.main import app
from app.models import (
    AuditEvent,
    AuthSession,
    DoctorReview,
    DischargeSummary,
    DraftVersion,
    Encounter,
    GenerationRun,
    NormalizationRun,
    Patient,
    ProcessingJob,
    Tenant,
    TenantMembership,
    UploadObject,
    User,
    ValidationIssue,
    ValidationResult,
)
from app.schemas.auth import UploadCreateRequest
from app.schemas.encounters import EncounterCreate, EncounterUpdate
from app.services.storage import InvalidUpload, StorageUnavailable
from app.services.storage_factory import get_upload_storage
import asyncio
import base64
import hashlib


class EncounterWorkflowTests(unittest.TestCase):
    def setUp(self) -> None:
        self.engine = create_engine("sqlite:///:memory:")

        @event.listens_for(self.engine, "connect")
        def enable_foreign_keys(connection, _record) -> None:
            cursor = connection.cursor()
            cursor.execute("PRAGMA foreign_keys=ON")
            cursor.close()

        Base.metadata.create_all(self.engine)

    def tearDown(self) -> None:
        Base.metadata.drop_all(self.engine)
        self.engine.dispose()

    def workspace(self, db: Session, name: str = "Hospital"):
        tenant = Tenant(name=name, status="active")
        user = User(username=name.lower(), email=f"{name.lower()}@example.invalid", status="active", email_verified=True)
        db.add_all([tenant, user])
        db.flush()
        db.add(TenantMembership(tenant_id=tenant.id, user_id=user.id, role="doctor", status="active"))
        patient = Patient(
            tenant_id=tenant.id, owner_user_id=user.id, patient_code=f"PT-{uuid4().hex[:10].upper()}",
            name="Synthetic Patient", phone="+919876543210",
        )
        db.add(patient)
        db.commit()
        return tenant, user, patient, AuthenticatedUser(user, AuthSession(user_id=user.id, token_hash="x" * 64), False)

    def request(self):
        return Request({
            "type": "http", "asgi": {"version": "3.0"}, "http_version": "1.1",
            "method": "POST", "scheme": "http", "path": "/upload", "raw_path": b"/upload",
            "query_string": b"", "root_path": "", "headers": [(b"origin", b"http://localhost:3000")],
            "client": ("testclient", 50000), "server": ("testserver", 80),
        })

    def test_create_two_encounters_and_resume_updated_draft(self) -> None:
        with Session(self.engine) as db:
            tenant, user, patient, identity = self.workspace(db)
            payload = EncounterCreate(
                patient_id=patient.id, template_type="medicine",
                clinical_notes=None, department="Cardiology",
            )
            first = create_encounter(payload, identity, db)
            second = create_encounter(payload, identity, db)

            self.assertNotEqual(first.id, second.id)
            self.assertEqual(first.patient.id, patient.id)
            self.assertIsNotNone(first.summary)
            self.assertEqual(len(list_patient_encounters(patient.id, identity, db)), 2)

            update = update_encounter(
                first.id,
                EncounterUpdate(template_type="surgical", clinical_notes="Updated notes"),
                identity, db,
            )
            self.assertEqual(update.summary.template_type, "surgical")
            self.assertEqual(update.summary.clinical_notes, "Updated notes")
            reopened = get_encounter(first.id, identity, db)
            self.assertEqual(reopened.summary.clinical_notes, "Updated notes")

    def test_one_summary_per_encounter_and_tenant_isolation(self) -> None:
        with Session(self.engine) as db:
            tenant, user, patient, identity = self.workspace(db)
            encounter = Encounter(
                tenant_id=tenant.id, patient_id=patient.id, encounter_number="ENC-TEST-1",
                created_by_user_id=user.id,
            )
            summary = DischargeSummary(
                tenant_id=tenant.id, patient_id=patient.id, encounter_id=encounter.id,
                template_type="standard", created_by_user_id=user.id, updated_by_user_id=user.id,
            )
            encounter.summary = summary
            db.add(encounter)
            db.commit()

            self.assertEqual(db.scalar(select(DischargeSummary).where(DischargeSummary.encounter_id == encounter.id)).id, summary.id)
            outsider_tenant, outsider_user, outsider_patient, outsider_identity = self.workspace(db, "Other Hospital")
            with self.assertRaises(HTTPException) as caught:
                get_encounter(encounter.id, outsider_identity, db)
            self.assertEqual(caught.exception.status_code, 404)

    def test_encounter_creation_is_tenant_scoped_and_uploads_remain_linked(self) -> None:
        with Session(self.engine) as db:
            tenant, user, patient, identity = self.workspace(db)
            encounter = create_encounter(EncounterCreate(patient_id=patient.id), identity, db)
            payload = UploadCreateRequest(
                content_type="application/pdf", size_bytes=12,
                checksum_sha256="A" * 43 + "=", encounter_id=encounter.id,
                original_filename="discharge-note.pdf",
            )
            with patch("app.api.uploads.get_upload_storage"):
                created = create_upload(
                    tenant.id, payload, self.request(), Response(), None, identity, db,
                )

            persisted = db.get(UploadObject, created.upload_id)
            self.assertEqual(persisted.encounter_id, encounter.id)
            self.assertEqual(persisted.original_filename, "discharge-note.pdf")
            with Session(self.engine) as fresh_db:
                rows = list_encounter_uploads(tenant.id, encounter.id, identity, fresh_db)
                self.assertEqual(len(rows), 1)
                self.assertEqual(rows[0].original_filename, "discharge-note.pdf")
                self.assertEqual(rows[0].status, "pending_upload")

    def test_upload_is_tenant_scoped_and_persisted_to_private_quarantine(self) -> None:
        with Session(self.engine) as db:
            tenant, _user, patient, identity = self.workspace(db)
            encounter = create_encounter(EncounterCreate(patient_id=patient.id), identity, db)
            body = b"%PDF-1.7 synthetic pdf"
            checksum = base64.b64encode(hashlib.sha256(body).digest()).decode("ascii")
            payload = UploadCreateRequest(content_type="application/pdf", size_bytes=len(body), checksum_sha256=checksum,
                                          encounter_id=encounter.id, original_filename="note.pdf")
            with patch("app.api.uploads.get_upload_storage"):
                upload = create_upload(tenant.id, payload, self.request(), Response(), None, identity, db)
            storage_key = f"discharge-uploads/{tenant.id}/quarantine/{upload.upload_id}"
            with patch("app.api.uploads.store_upload", return_value=storage_key) as store:
                request = Request({"type": "http", "asgi": {"version": "3.0"}, "http_version": "1.1",
                    "method": "PUT", "scheme": "http", "path": "/content", "raw_path": b"/content",
                    "query_string": b"", "root_path": "", "headers": [(b"content-length", str(len(body)).encode())],
                    "client": ("test", 1), "server": ("test", 80)})
                async def receive():
                    return {"type": "http.request", "body": body, "more_body": False}
                request = Request(request.scope, receive)
                result = asyncio.run(upload_content(tenant.id, upload.upload_id, request, None, identity, db))
                self.assertEqual(result.status, "pending_upload")
                persisted = db.get(UploadObject, upload.upload_id)
                self.assertEqual(persisted.storage_key, storage_key)
                store.assert_called_once_with(tenant.id, upload.upload_id, "application/pdf", len(body), checksum, body)

            other_tenant, _other_user, _other_patient, other_identity = self.workspace(db, "Other Tenant")
            request = Request({"type": "http", "asgi": {"version": "3.0"}, "http_version": "1.1",
                "method": "PUT", "scheme": "http", "path": "/content", "raw_path": b"/content",
                "query_string": b"", "root_path": "", "headers": [], "client": ("test", 1), "server": ("test", 80)})
            with self.assertRaises(HTTPException) as denied:
                asyncio.run(upload_content(other_tenant.id, upload.upload_id, request, None, other_identity, db))
            self.assertEqual(denied.exception.status_code, 404)

    def test_storage_unavailable_is_reported_and_invalid_content_is_rejected(self) -> None:
        with Session(self.engine) as db:
            tenant, _user, patient, identity = self.workspace(db)
            encounter = create_encounter(EncounterCreate(patient_id=patient.id), identity, db)
            payload = UploadCreateRequest(content_type="application/pdf", size_bytes=7,
                checksum_sha256=base64.b64encode(hashlib.sha256(b"%PDF-1").digest()).decode("ascii"),
                encounter_id=encounter.id, original_filename="note.pdf")
            with patch("app.api.uploads.get_upload_storage", side_effect=StorageUnavailable()):
                with self.assertRaises(HTTPException) as unavailable:
                    create_upload(tenant.id, payload, self.request(), Response(), None, identity, db)
            self.assertEqual(unavailable.exception.status_code, 503)

            with patch("app.api.uploads.get_upload_storage"):
                created = create_upload(tenant.id, payload, self.request(), Response(), None, identity, db)
            with patch("app.api.uploads.store_upload", side_effect=InvalidUpload("File content does not match PDF type")):
                bad = b"not pdf"
                request = Request({"type": "http", "asgi": {"version": "3.0"}, "http_version": "1.1",
                    "method": "PUT", "scheme": "http", "path": "/content", "raw_path": b"/content",
                    "query_string": b"", "root_path": "", "headers": [(b"content-length", b"7")],
                    "client": ("test", 1), "server": ("test", 80)})
                async def receive():
                    return {"type": "http.request", "body": bad, "more_body": False}
                with self.assertRaises(HTTPException) as invalid:
                    asyncio.run(upload_content(tenant.id, created.upload_id, Request(request.scope, receive), None, identity, db))
                self.assertEqual(invalid.exception.status_code, 422)
                self.assertEqual(db.get(UploadObject, created.upload_id).status, "rejected")

    def test_clean_document_retrieval_is_authenticated_and_tenant_scoped(self) -> None:
        with Session(self.engine) as db:
            tenant, _user, patient, identity = self.workspace(db)
            encounter = create_encounter(EncounterCreate(patient_id=patient.id), identity, db)
            body = b"%PDF-1.7 synthetic"
            checksum = base64.b64encode(hashlib.sha256(body).digest()).decode("ascii")
            upload = UploadObject(tenant_id=tenant.id, encounter_id=encounter.id, uploaded_by_user_id=identity.user.id,
                original_filename="private.pdf", storage_key=f"discharge-uploads/{tenant.id}/patient/upload",
                content_type="application/pdf",
                expected_bytes=len(body), checksum_sha256=checksum, status="clean")
            db.add(upload)
            db.commit()
            with patch("app.api.uploads.read_upload", return_value=body):
                downloaded = download_upload(tenant.id, upload.id, self.request(), Response(), identity, db)
            self.assertEqual(downloaded.body, body)
            self.assertEqual(downloaded.headers["cache-control"], "no-store")
            self.assertEqual(downloaded.headers["content-disposition"], 'attachment; filename="private.pdf"')

            other_tenant, _other_user, _other_patient, other_identity = self.workspace(db, "Different Tenant")
            with self.assertRaises(HTTPException) as denied:
                download_upload(other_tenant.id, upload.id, self.request(), Response(), other_identity, db)
            self.assertEqual(denied.exception.status_code, 404)

    def test_document_deletion_removes_private_asset_only_for_owning_tenant(self) -> None:
        with Session(self.engine) as db:
            tenant, _user, patient, identity = self.workspace(db)
            encounter = create_encounter(EncounterCreate(patient_id=patient.id), identity, db)
            upload = UploadObject(tenant_id=tenant.id, encounter_id=encounter.id, uploaded_by_user_id=identity.user.id,
                original_filename="private.pdf", storage_key="asset-id-to-delete", content_type="application/pdf",
                expected_bytes=8, checksum_sha256="A" * 43 + "=", status="quarantined")
            db.add(upload)
            db.commit()
            with patch("app.api.uploads.delete_upload_from_storage") as storage_delete:
                deleted = delete_upload(tenant.id, upload.id, self.request(), None, identity, db)
            self.assertEqual(deleted.status_code, 204)
            storage_delete.assert_called_once_with("asset-id-to-delete", "application/pdf", tenant.id)
            self.assertIsNone(db.get(UploadObject, upload.id))

            outsider_tenant, _outsider, _patient, outsider_identity = self.workspace(db, "Other Hospital")
            with self.assertRaises(HTTPException) as caught:
                list_encounter_uploads(outsider_tenant.id, encounter.id, outsider_identity, db)
            self.assertEqual(caught.exception.status_code, 404)

    def test_suspended_tenant_cannot_create_or_read_encounters(self) -> None:
        with Session(self.engine) as db:
            tenant, _user, patient, identity = self.workspace(db)
            encounter = create_encounter(EncounterCreate(patient_id=patient.id), identity, db)
            tenant.status = "suspended"
            db.commit()
            with self.assertRaises(HTTPException) as read_error:
                get_encounter(encounter.id, identity, db)
            self.assertEqual(read_error.exception.status_code, 403)
            with self.assertRaises(HTTPException) as create_error:
                create_encounter(EncounterCreate(patient_id=patient.id), identity, db)
            self.assertEqual(create_error.exception.status_code, 403)

    def test_delete_draft_encounter_removes_encounter_and_summary(self) -> None:
        with Session(self.engine) as db:
            tenant, user, patient, identity = self.workspace(db)
            encounter = create_encounter(EncounterCreate(patient_id=patient.id), identity, db)
            encounter_id = encounter.id

            # Verify draft exists
            drafts_before = list_drafts(identity, db)
            self.assertEqual(len(drafts_before), 1)

            # Delete the draft encounter (returns None on 204)
            delete_encounter(encounter_id, identity, db)

            # Verify draft is gone
            drafts_after = list_drafts(identity, db)
            self.assertEqual(len(drafts_after), 0)
            self.assertIsNone(db.get(Encounter, encounter_id))
            self.assertIsNone(db.get(DischargeSummary, encounter.summary.id))

    def test_delete_draft_encounter_removes_associated_uploads(self) -> None:
        with Session(self.engine) as db:
            tenant, user, patient, identity = self.workspace(db)
            encounter = create_encounter(EncounterCreate(patient_id=patient.id), identity, db)
            encounter_id = encounter.id

            # Add an upload
            upload = UploadObject(
                tenant_id=tenant.id, encounter_id=encounter_id, uploaded_by_user_id=user.id,
                original_filename="test.pdf", storage_key=f"discharge-uploads/{tenant.id}/{uuid4()}",
                content_type="application/pdf",
                expected_bytes=10, checksum_sha256="A" * 43 + "=", status="clean"
            )
            db.add(upload)
            db.commit()
            upload_id = upload.id

            # Delete the draft encounter
            with patch("app.api.encounters.delete_upload") as delete_upload_mock:
                delete_encounter(encounter_id, identity, db)

            # Verify upload is deleted
            self.assertIsNone(db.get(UploadObject, upload_id))
            delete_upload_mock.assert_called_once_with(
                upload.storage_key, upload.content_type, tenant.id
            )

    def test_delete_draft_encounter_retains_records_when_r2_cleanup_fails(self) -> None:
        with Session(self.engine) as db:
            tenant, user, patient, identity = self.workspace(db)
            encounter = create_encounter(EncounterCreate(patient_id=patient.id), identity, db)
            upload = UploadObject(
                tenant_id=tenant.id,
                encounter_id=encounter.id,
                uploaded_by_user_id=user.id,
                original_filename="test.pdf",
                storage_key=f"discharge-uploads/{tenant.id}/{uuid4()}",
                content_type="application/pdf",
                expected_bytes=10,
                checksum_sha256="A" * 43 + "=",
                status="clean",
            )
            db.add(upload)
            db.commit()

            with patch(
                "app.api.encounters.delete_upload",
                side_effect=StorageUnavailable("storage unavailable"),
            ), self.assertRaises(HTTPException) as caught:
                delete_encounter(encounter.id, identity, db)

            self.assertEqual(caught.exception.status_code, 503)
            self.assertIsNotNone(db.get(Encounter, encounter.id))
            self.assertIsNotNone(db.get(UploadObject, upload.id))

    def test_delete_approved_encounter_returns_409(self) -> None:
        with Session(self.engine) as db:
            tenant, user, patient, identity = self.workspace(db)
            encounter = create_encounter(EncounterCreate(patient_id=patient.id), identity, db)
            encounter_id = encounter.id

            # Approve the summary
            summary = db.get(DischargeSummary, encounter.summary.id)
            summary.status = "approved"
            db.commit()

            # Try to delete - should fail
            with self.assertRaises(HTTPException) as caught:
                delete_encounter(encounter_id, identity, db)
            self.assertEqual(caught.exception.status_code, 409)
            self.assertIn("Only draft summaries can be deleted", str(caught.exception.detail))

            # Verify encounter still exists
            self.assertIsNotNone(db.get(Encounter, encounter_id))

    def test_delete_encounter_tenant_isolation(self) -> None:
        with Session(self.engine) as db:
            tenant, user, patient, identity = self.workspace(db)
            encounter = create_encounter(EncounterCreate(patient_id=patient.id), identity, db)
            encounter_id = encounter.id

            # Create another tenant
            outsider_tenant, outsider_user, outsider_patient, outsider_identity = self.workspace(db, "Other Hospital")

            # Try to delete from other tenant - should 404
            with self.assertRaises(HTTPException) as caught:
                delete_encounter(encounter_id, outsider_identity, db)
            self.assertEqual(caught.exception.status_code, 404)

            # Verify encounter still exists for original tenant
            self.assertIsNotNone(db.get(Encounter, encounter_id))

    def test_cross_tenant_encounter_update_is_rejected(self) -> None:
        with Session(self.engine) as db:
            tenant, user, patient, identity = self.workspace(db, "Tenant A")
            encounter_response = create_encounter(EncounterCreate(patient_id=patient.id), identity, db)
            encounter_id = encounter_response.id
            original_tenant_id = tenant.id

            _other_tenant, _other_user, _other_patient, other_identity = self.workspace(db, "Tenant B")
            with self.assertRaises(HTTPException) as caught:
                update_encounter(
                    encounter_id,
                    EncounterUpdate(clinical_notes="unauthorized change"),
                    other_identity,
                    db,
                )

            self.assertEqual(caught.exception.status_code, 404)
            encounter = db.get(Encounter, encounter_id)
            self.assertEqual(encounter.tenant_id, original_tenant_id)
            self.assertIsNone(encounter.summary.clinical_notes)

    def test_delete_all_drafts_removes_multiple_drafts(self) -> None:
        with Session(self.engine) as db:
            tenant, user, patient, identity = self.workspace(db)
            encounter1 = create_encounter(EncounterCreate(patient_id=patient.id), identity, db)
            encounter2 = create_encounter(EncounterCreate(patient_id=patient.id), identity, db)

            drafts_before = list_drafts(identity, db)
            self.assertEqual(len(drafts_before), 2)

            result = delete_all_drafts(identity, db)
            self.assertEqual(result["deleted_count"], 2)

            drafts_after = list_drafts(identity, db)
            self.assertEqual(len(drafts_after), 0)
            self.assertIsNone(db.get(Encounter, encounter1.id))
            self.assertIsNone(db.get(Encounter, encounter2.id))
            self.assertIsNone(db.get(DischargeSummary, encounter1.summary.id))
            self.assertIsNone(db.get(DischargeSummary, encounter2.summary.id))

    def test_delete_all_drafts_removes_associated_uploads(self) -> None:
        with Session(self.engine) as db:
            tenant, user, patient, identity = self.workspace(db)
            encounter1 = create_encounter(EncounterCreate(patient_id=patient.id), identity, db)
            encounter2 = create_encounter(EncounterCreate(patient_id=patient.id), identity, db)

            # Add uploads
            upload1 = UploadObject(tenant_id=tenant.id, encounter_id=encounter1.id, uploaded_by_user_id=user.id,
                original_filename="test1.pdf", storage_key="key1", content_type="application/pdf",
                expected_bytes=10, checksum_sha256="A" * 43 + "=", status="clean")
            upload2 = UploadObject(tenant_id=tenant.id, encounter_id=encounter2.id, uploaded_by_user_id=user.id,
                original_filename="test2.pdf", storage_key="key2", content_type="application/pdf",
                expected_bytes=10, checksum_sha256="A" * 43 + "=", status="clean")
            db.add_all([upload1, upload2])
            db.commit()

            with patch("app.api.encounters.delete_upload") as delete_upload_mock:
                result = delete_all_drafts(identity, db)
            self.assertEqual(result["deleted_count"], 2)

            self.assertIsNone(db.get(UploadObject, upload1.id))
            self.assertIsNone(db.get(UploadObject, upload2.id))
            self.assertEqual(delete_upload_mock.call_count, 2)

    def test_delete_all_drafts_tenant_isolation(self) -> None:
        with Session(self.engine) as db:
            tenant, user, patient, identity = self.workspace(db)
            create_encounter(EncounterCreate(patient_id=patient.id), identity, db)

            outsider_tenant, outsider_user, outsider_patient, outsider_identity = self.workspace(db, "Other Hospital")
            create_encounter(EncounterCreate(patient_id=outsider_patient.id), outsider_identity, db)

            # Delete all drafts for first tenant
            result = delete_all_drafts(identity, db)
            self.assertEqual(result["deleted_count"], 1)

            # Outsider's draft should still exist
            outsider_drafts = list_drafts(outsider_identity, db)
            self.assertEqual(len(outsider_drafts), 1)

    def test_delete_all_drafts_empty_returns_zero(self) -> None:
        with Session(self.engine) as db:
            tenant, user, patient, identity = self.workspace(db)
            # No drafts created

            result = delete_all_drafts(identity, db)
            self.assertEqual(result["deleted_count"], 0)

    def test_list_drafts_is_tenant_scoped_and_avoids_per_row_queries(self) -> None:
        with Session(self.engine) as db:
            tenant, user, patient, identity = self.workspace(db)
            create_encounter(EncounterCreate(patient_id=patient.id), identity, db)
            create_encounter(EncounterCreate(patient_id=patient.id), identity, db)

            _outsider_tenant, _outsider_user, outsider_patient, outsider_identity = self.workspace(
                db, "Other Hospital"
            )
            create_encounter(EncounterCreate(patient_id=outsider_patient.id), outsider_identity, db)

            select_queries = 0

            def count_selects(_conn, _cursor, statement, _parameters, _context, _executemany) -> None:
                nonlocal select_queries
                if statement.lstrip().upper().startswith("SELECT"):
                    select_queries += 1

            event.listen(self.engine, "before_cursor_execute", count_selects)
            try:
                db.info["tenant_id"] = tenant.id
                drafts = list_drafts(identity, db)
            finally:
                db.info.pop("tenant_id", None)
                event.remove(self.engine, "before_cursor_execute", count_selects)

            self.assertEqual(len(drafts), 2)
            self.assertEqual({draft.tenant_id for draft in drafts}, {tenant.id})
            self.assertLessEqual(select_queries, 4)

    def test_delete_in_review_encounter_succeeds(self) -> None:
        with Session(self.engine) as db:
            tenant, user, patient, identity = self.workspace(db)
            encounter = create_encounter(EncounterCreate(patient_id=patient.id), identity, db)
            encounter_id = encounter.id

            # Set summary status to in_review
            summary = db.get(DischargeSummary, encounter.summary.id)
            summary.status = "in_review"
            db.commit()

            # This should succeed for in_review (returns 204, no content)
            from fastapi import Response
            response = Response()
            delete_encounter(encounter_id, identity, db)
            # Function returns None on 204, verify by checking DB
            self.assertIsNone(db.get(Encounter, encounter_id))
            self.assertIsNone(db.get(DischargeSummary, encounter.summary.id))


class DoctorReviewContractTests(unittest.TestCase):
    """HTTP-level contract tests for PATCH /v1/encounters/{id}/doctor-review.

    Verifies the frontend JSON-body contract (decision + optional comments) is
    accepted by the backend and that all security/workflow rules are preserved.
    """

    def setUp(self):
        self.engine = create_engine(
            "sqlite://",
            connect_args={"check_same_thread": False},
            poolclass=StaticPool,
        )

        @event.listens_for(self.engine, "connect")
        def enable_foreign_keys(connection, _record):
            cursor = connection.cursor()
            cursor.execute("PRAGMA foreign_keys=ON")
            cursor.close()

        Base.metadata.create_all(self.engine)
        self.db = Session(self.engine)

        self.tenant = Tenant(name="Review Hospital", status="active", timezone="Asia/Kolkata")
        self.doctor = User(
            username="dr.review", email="doctor@example.invalid",
            status="active", email_verified=True,
        )
        self.other_tenant = Tenant(name="Other Hospital", status="active", timezone="Asia/Kolkata")
        self.other_user = User(
            username="other.user", email="other@example.invalid",
            status="active", email_verified=True,
        )
        self.db.add_all([self.tenant, self.doctor, self.other_tenant, self.other_user])
        self.db.flush()
        self.db.add_all([
            TenantMembership(tenant_id=self.tenant.id, user_id=self.doctor.id, role="doctor", status="active"),
            TenantMembership(tenant_id=self.other_tenant.id, user_id=self.other_user.id, role="doctor", status="active"),
        ])
        self.patient = Patient(
            tenant_id=self.tenant.id, owner_user_id=self.doctor.id,
            patient_code="PT-REVIEW", name="Review Patient", phone="+919876543210",
        )
        self.db.add(self.patient)
        self.db.flush()
        self.other_patient = Patient(
            tenant_id=self.other_tenant.id, owner_user_id=self.other_user.id,
            patient_code="PT-OTHER", name="Other Patient", phone="+919876543211",
        )
        self.db.add(self.other_patient)
        self.db.flush()
        self.encounter = Encounter(
            tenant_id=self.tenant.id, patient_id=self.patient.id,
            encounter_number="ENC-REVIEW-1", created_by_user_id=self.doctor.id,
        )
        self.db.add(self.encounter)
        self.db.flush()
        self.other_encounter = Encounter(
            tenant_id=self.other_tenant.id, patient_id=self.other_patient.id,
            encounter_number="ENC-OTHER-1", created_by_user_id=self.other_user.id,
        )
        self.db.add(self.other_encounter)
        self.db.flush()
        self.summary = DischargeSummary(
            tenant_id=self.tenant.id, patient_id=self.patient.id,
            encounter_id=self.encounter.id, template_type="standard",
            status="draft", created_by_user_id=self.doctor.id, updated_by_user_id=self.doctor.id,
        )
        self.db.add(self.summary)
        self.db.flush()
        self.generation = GenerationRun(
            tenant_id=self.tenant.id, encounter_id=self.encounter.id,
            status="success", provider="mock", model="mock-v1", execution_id=uuid4(),
        )
        self.db.add(self.generation)
        self.db.flush()
        self.draft_version = DraftVersion(
            tenant_id=self.tenant.id, encounter_id=self.encounter.id,
            generation_id=self.generation.id, version_number=1,
            status="draft", content={
                "status": "draft", "requires_clinician_review": True,
                "sections": {"diagnosis": {"text": "Synthetic diagnosis for test"}},
            },
        )
        self.db.add(self.draft_version)
        self.db.flush()
        self.validation = ValidationResult(
            tenant_id=self.tenant.id, encounter_id=self.encounter.id,
            generation_run_id=self.generation.id, status="valid",
            can_proceed_to_review=True, summary="Valid test draft", issues=[],
        )
        self.db.add(self.validation)
        self.review = DoctorReview(
            tenant_id=self.tenant.id, encounter_id=self.encounter.id,
            draft_version_id=self.draft_version.id, reviewer_user_id=self.doctor.id,
            decision="requested_changes", comments=None,
        )
        self.db.add(self.review)
        self.summary.status = "in_review"
        self.db.commit()
        self.db.refresh(self.encounter)

        self.identity = AuthenticatedUser(self.doctor, AuthSession(user_id=self.doctor.id, token_hash="d" * 64), False)

        def db_dependency():
            yield self.db

        def identity_dependency():
            if self.identity is None:
                raise HTTPException(status_code=401, detail="Authentication required")
            return self.identity

        self._old_overrides = app.dependency_overrides.copy()
        app.dependency_overrides[get_db] = db_dependency
        app.dependency_overrides[get_authenticated_user] = identity_dependency
        self.client = TestClient(app)

    def tearDown(self):
        app.dependency_overrides.clear()
        app.dependency_overrides.update(self._old_overrides)
        self.db.close()
        Base.metadata.drop_all(self.engine)
        self.engine.dispose()

    def _url(self, encounter_id=None):
        return f"/v1/encounters/{encounter_id or self.encounter.id}/doctor-review"

    def _patch(self, decision=None, comments=None, encounter_id=None, json_body=None):
        if json_body is None:
            body = {}
            if decision is not None:
                body["decision"] = decision
            if comments is not None:
                body["comments"] = comments
            json_body = body
        if "expected_content_revision" not in json_body:
            json_body = {**json_body, "expected_content_revision": self.draft_version.content_revision}
        return self.client.patch(
            self._url(encounter_id) + self._review_query(),
            json=json_body,
            headers={"Origin": "http://localhost:3000"},
        )

    def _review_query(self):
        return f"?execution_id={self.generation.execution_id}&draft_version_id={self.draft_version.id}"

    def _post(self, encounter_id=None, query=None):
        return self.client.post(
            self._url(encounter_id) + (query if query is not None else self._review_query()),
            headers={"Origin": "http://localhost:3000"},
        )

    def _refresh_summary(self):
        self.db.expire_all()
        return self.db.get(DischargeSummary, self.summary.id)

    def _latest_review(self):
        return self.db.scalar(
            select(DoctorReview)
            .where(DoctorReview.encounter_id == self.encounter.id)
            .order_by(DoctorReview.reviewed_at.desc())
            .limit(1)
        )

    def test_approve_via_json_body(self):
        response = self._patch("approved", json_body={"decision": "approved"})
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json()["summary"]["status"], "approved")
        summary = self._refresh_summary()
        self.assertEqual(summary.status, "approved")
        review = self._latest_review()
        self.assertEqual(review.decision, "approved")
        self.assertIsNone(review.comments)
        self.assertEqual(self.db.get(DraftVersion, self.draft_version.id).status, "approved")

    def test_reject_via_json_body(self):
        response = self._patch("rejected")
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json()["summary"]["status"], "draft")
        summary = self._refresh_summary()
        self.assertEqual(summary.status, "draft")
        review = self._latest_review()
        self.assertEqual(review.decision, "rejected")

    def test_requested_changes_via_json_body(self):
        response = self._patch("requested_changes")
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json()["summary"]["status"], "draft")
        review = self._latest_review()
        self.assertEqual(review.decision, "requested_changes")

    def test_comments_are_optional_and_preserved(self):
        response = self._patch("approved", comments="Looks good, discharge recommended.")
        self.assertEqual(response.status_code, 200, response.text)
        review = self._latest_review()
        self.assertEqual(review.comments, "Looks good, discharge recommended.")

    def test_missing_decision_is_422(self):
        response = self._patch(json_body={})
        self.assertEqual(response.status_code, 422)

    def test_invalid_decision_is_422(self):
        response = self._patch(json_body={"decision": "bogus"})
        self.assertEqual(response.status_code, 422)

    def test_unauthorized_is_401(self):
        self.identity = None
        response = self._patch("approved")
        self.assertEqual(response.status_code, 401)

    def test_wrong_tenant_encounter_is_404(self):
        response = self._patch("approved", encounter_id=self.other_encounter.id)
        self.assertEqual(response.status_code, 404)

    def test_already_approved_summary_is_409(self):
        self.summary.status = "approved"
        self.db.commit()
        response = self._patch("approved")
        self.assertEqual(response.status_code, 409, response.text)

    def test_doctor_can_initiate_review_for_valid_persisted_draft_and_retry_is_idempotent(self):
        self.summary.status = "draft"
        self.db.delete(self.review)
        self.db.commit()
        first = self._post()
        self.assertEqual(first.status_code, 200, first.text)
        self.assertEqual(first.json()["summary"]["status"], "in_review")
        self.assertEqual(self.db.query(DoctorReview).filter_by(draft_version_id=self.draft_version.id).count(), 1)
        self.assertEqual(self.db.get(DraftVersion, self.draft_version.id).status, "in_review")
        second = self._post()
        self.assertEqual(second.status_code, 200, second.text)
        self.assertEqual(self.db.query(DoctorReview).filter_by(draft_version_id=self.draft_version.id).count(), 1)

    def test_approval_before_initiation_is_rejected(self):
        self.summary.status = "draft"
        self.db.delete(self.review)
        self.db.commit()
        response = self._patch("approved", json_body={"decision": "approved"})
        self.assertEqual(response.status_code, 409, response.text)

    def test_medical_staff_can_initiate_and_approve_review(self):
        membership = self.db.scalar(select(TenantMembership).where(
            TenantMembership.tenant_id == self.tenant.id,
            TenantMembership.user_id == self.doctor.id,
        ))
        membership.role = "medical_staff"
        self.summary.status = "draft"
        self.db.delete(self.review)
        self.db.commit()

        started = self._post()
        self.assertEqual(started.status_code, 200, started.text)
        self.assertEqual(started.json()["summary"]["status"], "in_review")

        approved = self._patch("approved", json_body={"decision": "approved"})
        self.assertEqual(approved.status_code, 200, approved.text)
        self.assertEqual(approved.json()["summary"]["status"], "approved")
        review = self._latest_review()
        self.assertEqual(review.decision, "approved")
        self.assertEqual(review.reviewer_user_id, self.doctor.id)

    def test_hospital_admin_can_initiate_and_approve_review(self):
        membership = self.db.scalar(select(TenantMembership).where(
            TenantMembership.tenant_id == self.tenant.id,
            TenantMembership.user_id == self.doctor.id,
        ))
        membership.role = "hospital_admin"
        self.summary.status = "draft"
        self.db.delete(self.review)
        self.db.commit()

        started = self._post()
        self.assertEqual(started.status_code, 200, started.text)
        approved = self._patch("approved", json_body={"decision": "approved"})
        self.assertEqual(approved.status_code, 200, approved.text)
        self.assertEqual(approved.json()["summary"]["status"], "approved")
        self.assertEqual(self._latest_review().reviewer_user_id, self.doctor.id)

    def test_validation_findings_allow_review_and_require_approval_acknowledgment(self):
        self.summary.status = "draft"
        self.db.delete(self.review)
        self.validation.status = "critical"
        self.validation.can_proceed_to_review = False
        self.validation.issues = [{
            "severity": "critical",
            "field": "final_diagnosis",
            "description": "No confirmed final diagnosis is documented.",
            "source_references": ["upload:source#page:1"],
            "section": "final_diagnosis",
        }]
        self.db.add(ValidationIssue(
            validation_result_id=self.validation.id,
            severity="critical",
            field="final_diagnosis",
            description="No confirmed final diagnosis is documented.",
            source_references=["upload:source#page:1"],
            section="final_diagnosis",
        ))
        self.db.commit()
        review_response = self._post()
        self.assertEqual(review_response.status_code, 200, review_response.text)
        self.assertEqual(review_response.json()["summary"]["status"], "in_review")
        edited = self.client.patch(
            f"/v1/encounters/{self.encounter.id}/draft/sections/diagnosis",
            json={
                "draft_version_id": str(self.draft_version.id),
                "expected_content_revision": self.draft_version.content_revision,
                "text": "Doctor-edited provisional diagnosis; final diagnosis remains undocumented.",
            },
            headers={"Origin": "http://localhost:3000"},
        )
        self.assertEqual(edited.status_code, 200, edited.text)
        self.assertIn("Doctor-edited provisional diagnosis", edited.json()["text"])

        stale_approval = self._patch("approved", json_body={
            "decision": "approved",
            "comments": "Reviewed",
            "acknowledge_unresolved_findings": True,
        })
        self.assertEqual(stale_approval.status_code, 409, stale_approval.text)
        self.assertIn("out of date", stale_approval.json()["detail"].lower())

        revalidated = self.client.post(
            f"/v1/encounters/{self.encounter.id}/validate?draft_version_id={self.draft_version.id}",
            headers={"Origin": "http://localhost:3000"},
        )
        self.assertEqual(revalidated.status_code, 200, revalidated.text)
        self.assertTrue(revalidated.json()["executed"])

        missing_acknowledgment = self._patch(
            "approved", json_body={"decision": "approved", "comments": "Reviewed"}
        )
        self.assertEqual(missing_acknowledgment.status_code, 409, missing_acknowledgment.text)

        approved = self._patch("approved", json_body={
            "decision": "approved",
            "comments": "Reviewed against the source record.",
            "acknowledge_unresolved_findings": True,
        })
        self.assertEqual(approved.status_code, 200, approved.text)
        review = self._latest_review()
        self.assertIn("[clinical-findings-acknowledged]", review.comments)
        self.assertIn("No confirmed final diagnosis is documented.", review.comments)
        self.assertIn("Reviewed against the source record.", review.comments)
        event = self.db.query(AuditEvent).filter_by(
            action="encounter.doctor_review.approved",
            tenant_id=self.tenant.id,
            resource_id=self.encounter.id,
        ).one()
        self.assertEqual(event.reason_code, "approved_with_unresolved_findings")

    def test_medical_staff_can_edit_draft_sections_for_finalization(self):
        """Appropriately authorized hospital users can edit draft sections as part of
        the finalization and approval workflow."""
        membership = self.db.scalar(select(TenantMembership).where(
            TenantMembership.tenant_id == self.tenant.id,
            TenantMembership.user_id == self.doctor.id,
        ))
        membership.role = "medical_staff"
        self.db.commit()
        response = self.client.patch(
            f"/v1/encounters/{self.encounter.id}/draft/sections/diagnosis",
            json={
                "draft_version_id": str(self.draft_version.id),
                "expected_content_revision": self.draft_version.content_revision,
                "text": "Changed text",
            },
            headers={"Origin": "http://localhost:3000"},
        )
        self.assertEqual(response.status_code, 200, response.text)
        self.assertIn("Changed text", response.json()["text"])
        self.assertEqual(response.json()["draft_version_id"], str(self.draft_version.id))
        self.assertEqual(response.json()["content_revision"], self.draft_version.content_revision)

    def test_stale_review_decision_conflicts_after_section_edit(self):
        reviewed_revision = self.draft_version.content_revision
        edited = self.client.patch(
            f"/v1/encounters/{self.encounter.id}/draft/sections/diagnosis",
            json={
                "draft_version_id": str(self.draft_version.id),
                "expected_content_revision": reviewed_revision,
                "text": "Updated by another review session",
            },
            headers={"Origin": "http://localhost:3000"},
        )
        self.assertEqual(edited.status_code, 200, edited.text)
        stale_decision = self._patch(
            json_body={
                "decision": "approved",
                "expected_content_revision": reviewed_revision,
            }
        )
        self.assertEqual(stale_decision.status_code, 409, stale_decision.text)
        self.assertEqual(self._refresh_summary().status, "in_review")

    def test_mismatched_draft_or_execution_is_rejected(self):
        self.summary.status = "draft"
        self.db.delete(self.review)
        self.db.commit()
        self.assertEqual(self._post(query=f"?execution_id={uuid4()}&draft_version_id={self.draft_version.id}").status_code, 404)
        self.assertEqual(self._post(query=f"?execution_id={self.generation.execution_id}&draft_version_id={uuid4()}").status_code, 404)

    def test_rejection_preserves_decision_and_returns_draft_to_rework(self):
        response = self._patch("rejected", json_body={"decision": "rejected", "comments": "Please correct the diagnosis."})
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(self._refresh_summary().status, "draft")
        review = self._latest_review()
        self.assertEqual(review.decision, "rejected")
        self.assertEqual(review.comments, "Please correct the diagnosis.")
        self.assertEqual(self.db.get(DraftVersion, self.draft_version.id).status, "draft")

    def test_audit_event_recorded_on_approve(self):
        self._patch("approved")
        event = self.db.query(AuditEvent).filter_by(
            action="encounter.doctor_review.approved",
            tenant_id=self.tenant.id,
            resource_id=self.encounter.id,
        ).one()
        self.assertEqual(event.outcome, "success")
        self.assertEqual(event.reason_code, "approved")

    def test_query_param_only_decision_is_rejected_by_body_contract(self):
        response = self.client.patch(
            f"{self._url()}?decision=approved",
            headers={"Origin": "http://localhost:3000"},
        )
        self.assertEqual(response.status_code, 422)


class PipelineStatusContractTests(unittest.TestCase):
    """HTTP-level contract tests for GET /v1/encounters/{id}/pipeline-status.

    Verifies persisted pipeline state is exposed correctly for refresh recovery
    and that all security/workflow rules are preserved.
    """

    def setUp(self):
        self.engine = create_engine(
            "sqlite://",
            connect_args={"check_same_thread": False},
            poolclass=StaticPool,
        )

        @event.listens_for(self.engine, "connect")
        def enable_foreign_keys(connection, _record):
            cursor = connection.cursor()
            cursor.execute("PRAGMA foreign_keys=ON")
            cursor.close()

        Base.metadata.create_all(self.engine)
        self.db = Session(self.engine)

        self.tenant = Tenant(name="Pipeline Hospital", status="active", timezone="Asia/Kolkata")
        self.doctor = User(
            username="dr.pipe", email="doctor.pipe@example.invalid",
            status="active", email_verified=True,
        )
        self.other_tenant = Tenant(name="Other Hospital", status="active", timezone="Asia/Kolkata")
        self.other_user = User(
            username="other.pipe", email="other.pipe@example.invalid",
            status="active", email_verified=True,
        )
        self.db.add_all([self.tenant, self.doctor, self.other_tenant, self.other_user])
        self.db.flush()
        self.db.add_all([
            TenantMembership(tenant_id=self.tenant.id, user_id=self.doctor.id, role="doctor", status="active"),
            TenantMembership(tenant_id=self.other_tenant.id, user_id=self.other_user.id, role="doctor", status="active"),
        ])
        self.patient = Patient(
            tenant_id=self.tenant.id, owner_user_id=self.doctor.id,
            patient_code="PT-PIPE", name="Pipeline Patient", phone="+919876543210",
        )
        self.db.add(self.patient)
        self.db.flush()
        self.encounter = Encounter(
            tenant_id=self.tenant.id, patient_id=self.patient.id,
            encounter_number="ENC-PIPE-1", created_by_user_id=self.doctor.id,
        )
        self.db.add(self.encounter)
        self.db.flush()
        self.summary = DischargeSummary(
            tenant_id=self.tenant.id, patient_id=self.patient.id,
            encounter_id=self.encounter.id, template_type="standard",
            status="draft", created_by_user_id=self.doctor.id, updated_by_user_id=self.doctor.id,
        )
        self.db.add(self.summary)
        self.db.commit()

        self.identity = AuthenticatedUser(self.doctor, AuthSession(user_id=self.doctor.id, token_hash="d" * 64), False)

        def db_dependency():
            yield self.db

        def identity_dependency():
            if self.identity is None:
                raise HTTPException(status_code=401, detail="Authentication required")
            return self.identity

        self._old_overrides = app.dependency_overrides.copy()
        app.dependency_overrides[get_db] = db_dependency
        app.dependency_overrides[get_authenticated_user] = identity_dependency
        self.client = TestClient(app)

    def tearDown(self):
        app.dependency_overrides.clear()
        app.dependency_overrides.update(self._old_overrides)
        self.db.close()
        Base.metadata.drop_all(self.engine)
        self.engine.dispose()

    def _url(self, encounter_id=None):
        return f"/v1/encounters/{encounter_id or self.encounter.id}/pipeline-status"

    def _get(self, encounter_id=None):
        return self.client.get(
            self._url(encounter_id),
            headers={"Origin": "http://localhost:3000"},
        )

    def _make_generation(self, status="success", provider="mock", model="mock-v1", created_at=None,
                         version_number=None):
        run = GenerationRun(
            tenant_id=self.tenant.id, encounter_id=self.encounter.id,
            status=status, provider=provider, model=model,
        )
        if created_at is not None:
            run.created_at = created_at
        self.db.add(run)
        self.db.flush()
        if version_number is None:
            max_version = self.db.scalar(
                select(DraftVersion.version_number)
                .where(DraftVersion.encounter_id == self.encounter.id)
                .order_by(DraftVersion.version_number.desc())
                .limit(1)
            )
            version_number = (max_version or 0) + 1
        version = DraftVersion(
            tenant_id=self.tenant.id, encounter_id=self.encounter.id,
            generation_id=run.id, version_number=version_number, status="draft",
        )
        self.db.add(version)
        self.db.flush()
        return run, version

    def _make_validation(self, generation, status="valid", can_proceed=True, issues=None):
        vr = ValidationResult(
            tenant_id=self.tenant.id, encounter_id=self.encounter.id,
            generation_run_id=generation.id, status=status,
            can_proceed_to_review=can_proceed, summary="validation summary",
            issues=issues or [],
        )
        self.db.add(vr)
        self.db.flush()
        for issue in issues or []:
            self.db.add(ValidationIssue(
                validation_result_id=vr.id,
                severity=issue["severity"], field=issue["field"],
                description=issue["description"],
                source_references=list(issue.get("source_references", [])),
                section=issue.get("section"),
            ))
        self.db.commit()
        return vr

    def _make_job(self, status="completed", job_type="discharge_summary_generation", created_at=None,
                  failure_details=None):
        job = ProcessingJob(
            tenant_id=self.tenant.id, encounter_id=self.encounter.id,
            job_type=job_type, status=status, retry_count=0,
            failure_details=failure_details,
        )
        if created_at is not None:
            job.created_at = created_at
        self.db.add(job)
        self.db.flush()
        return job

    def _make_normalization(self, status="success", provider="mock", model="mock-v1", created_at=None,
                            warnings=None, errors=None):
        nr = NormalizationRun(
            tenant_id=self.tenant.id, encounter_id=self.encounter.id,
            provider=provider, model=model, status=status,
            warnings=list(warnings) if warnings else None,
            errors=list(errors) if errors else None,
        )
        if created_at is not None:
            nr.created_at = created_at
        self.db.add(nr)
        self.db.flush()
        return nr

    def _make_job_with_execution(self, status="completed", execution_id=None,
                                  job_type="discharge_summary_generation", created_at=None,
                                  failure_details=None):
        job = ProcessingJob(
            tenant_id=self.tenant.id, encounter_id=self.encounter.id,
            job_type=job_type, status=status, retry_count=0,
            execution_id=execution_id, failure_details=failure_details,
        )
        if created_at is not None:
            job.created_at = created_at
        self.db.add(job)
        self.db.flush()
        return job

    def _make_generation_with_execution(self, status="success", execution_id=None,
                                         provider="mock", model="mock-v1", created_at=None,
                                         version_number=None):
        run = GenerationRun(
            tenant_id=self.tenant.id, encounter_id=self.encounter.id,
            status=status, provider=provider, model=model,
            execution_id=execution_id,
        )
        if created_at is not None:
            run.created_at = created_at
        self.db.add(run)
        self.db.flush()
        if version_number is None:
            max_version = self.db.scalar(
                select(DraftVersion.version_number)
                .where(DraftVersion.encounter_id == self.encounter.id)
                .order_by(DraftVersion.version_number.desc())
                .limit(1)
            )
            version_number = (max_version or 0) + 1
        version = DraftVersion(
            tenant_id=self.tenant.id, encounter_id=self.encounter.id,
            generation_id=run.id, version_number=version_number, status="draft",
        )
        self.db.add(version)
        self.db.flush()
        return run, version

    def _make_normalization_with_execution(self, status="success", execution_id=None,
                                            provider="mock", model="mock-v1", created_at=None,
                                            warnings=None, errors=None):
        nr = NormalizationRun(
            tenant_id=self.tenant.id, encounter_id=self.encounter.id,
            provider=provider, model=model, status=status,
            execution_id=execution_id,
            warnings=list(warnings) if warnings else None,
            errors=list(errors) if errors else None,
        )
        if created_at is not None:
            nr.created_at = created_at
        self.db.add(nr)
        self.db.flush()
        return nr

    def test_no_pipeline_activity(self):
        response = self._get()
        self.assertEqual(response.status_code, 200, response.text)
        data = response.json()
        self.assertEqual(data["encounter_id"], str(self.encounter.id))
        self.assertEqual(data["overall_status"], "not_started")
        self.assertIsNone(data["job_status"])
        self.assertFalse(data["draft_exists"])
        self.assertIsNone(data["draft_version_id"])
        self.assertFalse(data["can_proceed_to_doctor_review"])
        self.assertFalse(data["doctor_review_completed"])
        self.assertFalse(data["pdf_eligible"])

    def test_queued_pipeline(self):
        self._make_job(status="queued")
        self.db.commit()
        response = self._get()
        self.assertEqual(response.status_code, 200, response.text)
        data = response.json()
        self.assertEqual(data["overall_status"], "queued")
        self.assertEqual(data["job_status"], "queued")

    def test_running_pipeline(self):
        self._make_job(status="running")
        self.db.commit()
        response = self._get()
        self.assertEqual(response.status_code, 200, response.text)
        data = response.json()
        self.assertEqual(data["overall_status"], "running")
        self.assertEqual(data["job_status"], "running")

    def test_successful_pipeline_with_draft(self):
        exec_id = uuid4()
        t = datetime(2026, 1, 1, 12, 0, 0, tzinfo=timezone.utc)
        self._make_job_with_execution(status="completed", execution_id=exec_id, created_at=t)
        generation, version = self._make_generation_with_execution(
            status="success", execution_id=exec_id, created_at=t
        )
        self._make_validation(generation, status="valid", can_proceed=True)
        self.db.commit()
        response = self._get()
        self.assertEqual(response.status_code, 200, response.text)
        data = response.json()
        self.assertEqual(data["overall_status"], "success")
        self.assertEqual(data["job_status"], "completed")
        self.assertTrue(data["draft_exists"])
        self.assertEqual(data["draft_version_id"], str(version.id))
        self.assertEqual(data["draft_version_number"], 1)
        self.assertEqual(data["draft_status"], "draft")
        self.assertTrue(data["can_proceed_to_doctor_review"])
        self.assertFalse(data["doctor_review_completed"])
        self.assertFalse(data["pdf_eligible"])

    def test_partial_pipeline(self):
        exec_id = uuid4()
        t = datetime(2026, 1, 1, 12, 0, 0, tzinfo=timezone.utc)
        self._make_job_with_execution(status="completed", execution_id=exec_id, created_at=t)
        generation, _ = self._make_generation_with_execution(
            status="partial", execution_id=exec_id, created_at=t
        )
        self._make_validation(
            generation,
            status="warnings",
            can_proceed=False,
            issues=[{
                "severity": "warning",
                "field": "final_diagnosis",
                "description": "Final diagnosis needs clinician review.",
                "source_references": [],
                "section": "final_diagnosis",
            }],
        )
        self.db.commit()
        response = self._get()
        self.assertEqual(response.status_code, 200, response.text)
        data = response.json()
        self.assertEqual(data["overall_status"], "partial")
        self.assertTrue(data["draft_exists"])
        self.assertFalse(data["validation_can_proceed_to_review"])
        self.assertTrue(data["can_proceed_to_doctor_review"])

    def test_failed_pipeline(self):
        self._make_job_with_execution(status="failed", execution_id=uuid4(), failure_details="Provider timeout")
        self.db.commit()
        response = self._get()
        self.assertEqual(response.status_code, 200, response.text)
        data = response.json()
        self.assertEqual(data["overall_status"], "error")
        self.assertEqual(data["job_status"], "failed")
        self.assertIn("Provider timeout", data["errors"])

    def test_multiple_attempts_selects_latest(self):
        exec_1 = uuid4()
        exec_2 = uuid4()
        base = datetime(2026, 1, 1, 12, 0, 0, tzinfo=timezone.utc)
        t2 = base + timedelta(seconds=1)

        self._make_job_with_execution(status="completed", execution_id=exec_1, created_at=base)
        run_a, version_a = self._make_generation_with_execution(
            status="success", execution_id=exec_1, provider="mock-a", created_at=base
        )
        self._make_validation(run_a, status="valid", can_proceed=True)

        self._make_job_with_execution(status="completed", execution_id=exec_2, created_at=t2)
        run_b, version_b = self._make_generation_with_execution(
            status="success", execution_id=exec_2, provider="mock-b", created_at=t2
        )
        self._make_validation(run_b, status="valid", can_proceed=True)
        self.db.commit()
        response = self._get()
        self.assertEqual(response.status_code, 200, response.text)
        data = response.json()
        # Latest attempt (exec_2) must be selected, not exec_1.
        self.assertEqual(data["draft_version_id"], str(version_b.id))
        self.assertEqual(data["provider_modes"].get("generation"), "mock-b")
        self.assertEqual(data["draft_status"], "draft")

    def test_attempt_consistency(self):
        """Selected generation, draft version, and validation belong to the same attempt."""
        exec_id = uuid4()
        t = datetime(2026, 1, 1, 12, 0, 0, tzinfo=timezone.utc)
        self._make_job_with_execution(status="completed", execution_id=exec_id, created_at=t)
        generation, version = self._make_generation_with_execution(
            status="success", execution_id=exec_id, created_at=t
        )
        vr = self._make_validation(generation, status="valid", can_proceed=True)
        self.db.commit()
        response = self._get()
        self.assertEqual(response.status_code, 200, response.text)
        data = response.json()
        self.assertEqual(data["draft_version_id"], str(version.id))
        self.assertTrue(data["validation_can_proceed_to_review"])
        # Validation result linked to the same generation run.
        self.assertEqual(str(vr.generation_run_id), str(generation.id))

    def test_validation_issues_and_warnings_errors(self):
        exec_id = uuid4()
        t = datetime(2026, 1, 1, 12, 0, 0, tzinfo=timezone.utc)
        self._make_job_with_execution(status="completed", execution_id=exec_id, created_at=t)
        generation, _ = self._make_generation_with_execution(
            status="success", execution_id=exec_id, created_at=t
        )
        issues = [
            {"severity": "error", "field": "final_diagnosis", "description": "Missing final diagnosis",
             "source_references": ["upload:uuid#page:1"], "section": "diagnosis"},
            {"severity": "warning", "field": "medications", "description": "Dosage unclear",
             "source_references": [], "section": "medications"},
        ]
        self._make_validation(generation, status="errors", can_proceed=False, issues=issues)
        self._make_normalization_with_execution(
            status="success", execution_id=exec_id, warnings=["norm warning"], errors=["norm error"], created_at=t
        )
        self.db.commit()
        response = self._get()
        self.assertEqual(response.status_code, 200, response.text)
        data = response.json()
        self.assertEqual(len(data["validation_issues"]), 2)
        self.assertEqual(data["validation_issues"][0]["severity"], "error")
        self.assertEqual(data["validation_issues"][0]["field"], "final_diagnosis")
        self.assertEqual(data["validation_issues"][0]["source_references"], ["upload:uuid#page:1"])
        self.assertFalse(data["validation_can_proceed_to_review"])
        self.assertIn("norm warning", data["warnings"])
        self.assertIn("norm error", data["errors"])

    def test_missing_optional_records(self):
        exec_id = uuid4()
        t = datetime(2026, 1, 1, 12, 0, 0, tzinfo=timezone.utc)
        self._make_job_with_execution(status="completed", execution_id=exec_id, created_at=t)
        generation, version = self._make_generation_with_execution(
            status="success", execution_id=exec_id, created_at=t
        )
        # No validation result, no normalization run.
        self.db.commit()
        response = self._get()
        self.assertEqual(response.status_code, 200, response.text)
        data = response.json()
        self.assertTrue(data["draft_exists"])
        self.assertEqual(data["draft_version_id"], str(version.id))
        self.assertEqual(data["validation_issues"], [])
        self.assertFalse(data["validation_can_proceed_to_review"])
        self.assertFalse(data["can_proceed_to_doctor_review"])

    def test_unauthorized_access(self):
        self.identity = None
        response = self._get()
        self.assertEqual(response.status_code, 401)

    def test_cross_tenant_access_is_404(self):
        other_patient = Patient(
            tenant_id=self.other_tenant.id, owner_user_id=self.other_user.id,
            patient_code="PT-OTHER-PIPE", name="Other Patient", phone="+919876543211",
        )
        self.db.add(other_patient)
        self.db.flush()
        other_encounter = Encounter(
            tenant_id=self.other_tenant.id, patient_id=other_patient.id,
            encounter_number="ENC-OTHER-PIPE", created_by_user_id=self.other_user.id,
        )
        self.db.add(other_encounter)
        self.db.commit()
        response = self._get(encounter_id=other_encounter.id)
        self.assertEqual(response.status_code, 404)

    def test_non_existent_encounter(self):
        response = self._get(encounter_id=uuid4())
        self.assertEqual(response.status_code, 404)

    def test_deterministic_ordering_when_timestamps_tie(self):
        """Same created_at across attempts: execution_id correlation selects
        deterministically, not by timestamp."""
        exec_1 = uuid4()
        exec_2 = uuid4()
        fixed = datetime(2026, 1, 1, 12, 0, 0, tzinfo=timezone.utc)

        self._make_job_with_execution(status="completed", execution_id=exec_1, created_at=fixed)
        run_a, version_a = self._make_generation_with_execution(
            status="success", execution_id=exec_1, provider="mock-a", created_at=fixed
        )

        self._make_job_with_execution(status="completed", execution_id=exec_2, created_at=fixed)
        run_b, version_b = self._make_generation_with_execution(
            status="error", execution_id=exec_2, provider="mock-b", created_at=fixed
        )
        self.db.commit()

        # Ordering by execution_id (from latest job) is fully deterministic.
        # Repeated calls must return the same attempt.
        first = self._get().json()
        second = self._get().json()
        self.assertEqual(first["draft_version_id"], second["draft_version_id"])
        self.assertEqual(first["provider_modes"].get("generation"), second["provider_modes"].get("generation"))
        # The selected attempt must be one of the two created runs.
        self.assertIn(first["draft_version_id"], [str(version_a.id), str(version_b.id)])

    def test_successful_attempt_1_then_running_attempt_2(self):
        """Attempt 1 succeeds; Attempt 2 is running. Endpoint reports Attempt 2's
        running state without exposing Attempt 1's draft as current."""
        exec_1 = uuid4()
        exec_2 = uuid4()
        t1 = datetime(2026, 1, 1, 12, 0, 0, tzinfo=timezone.utc)
        t2 = datetime(2026, 1, 2, 12, 0, 0, tzinfo=timezone.utc)

        self._make_job_with_execution(status="completed", execution_id=exec_1, created_at=t1)
        gen_1, ver_1 = self._make_generation_with_execution(
            status="success", execution_id=exec_1, version_number=1, created_at=t1
        )
        self._make_validation(gen_1, status="valid", can_proceed=True)

        # Attempt 2: running, no generation yet. Created after Attempt 1.
        self._make_job_with_execution(
            status="running", execution_id=exec_2, created_at=t2,
        )
        self.db.commit()

        response = self._get()
        self.assertEqual(response.status_code, 200, response.text)
        data = response.json()
        self.assertEqual(data["overall_status"], "running")
        self.assertEqual(data["job_status"], "running")
        # Attempt 1's draft must NOT be exposed as current (different execution).
        self.assertFalse(data["draft_exists"])
        self.assertIsNone(data["draft_version_id"])
        self.assertFalse(data["can_proceed_to_doctor_review"])
        self.assertFalse(data["pdf_eligible"])

    def test_successful_attempt_1_then_failed_attempt_2_before_generation(self):
        """Attempt 1 succeeds; Attempt 2 fails before creating a GenerationRun.
        Endpoint reports error and does not expose Attempt 1's draft as current."""
        exec_1 = uuid4()
        exec_2 = uuid4()
        t1 = datetime(2026, 1, 1, 12, 0, 0, tzinfo=timezone.utc)
        t2 = datetime(2026, 1, 2, 12, 0, 0, tzinfo=timezone.utc)

        self._make_job_with_execution(status="completed", execution_id=exec_1, created_at=t1)
        gen_1, ver_1 = self._make_generation_with_execution(
            status="success", execution_id=exec_1, version_number=1, created_at=t1
        )
        self._make_validation(gen_1, status="valid", can_proceed=True)

        # Attempt 2: failed, no generation.
        self._make_job_with_execution(
            status="failed", execution_id=exec_2,
            failure_details="Provider timeout", created_at=t2,
        )
        self.db.commit()

        response = self._get()
        self.assertEqual(response.status_code, 200, response.text)
        data = response.json()
        self.assertEqual(data["overall_status"], "error")
        self.assertEqual(data["job_status"], "failed")
        self.assertIn("Provider timeout", data["errors"])
        # Attempt 1's draft must NOT be exposed as current (different execution).
        self.assertFalse(data["draft_exists"])
        self.assertIsNone(data["draft_version_id"])
        self.assertFalse(data["can_proceed_to_doctor_review"])

    def test_successful_attempt_1_then_successful_attempt_2(self):
        """Both attempts succeed. Endpoint reports Attempt 2's data, not Attempt 1's."""
        exec_1 = uuid4()
        exec_2 = uuid4()
        t1 = datetime(2026, 1, 1, 12, 0, 0, tzinfo=timezone.utc)
        t2 = datetime(2026, 1, 2, 12, 0, 0, tzinfo=timezone.utc)

        self._make_job_with_execution(status="completed", execution_id=exec_1, created_at=t1)
        gen_1, ver_1 = self._make_generation_with_execution(
            status="success", execution_id=exec_1, provider="mock-a", version_number=1, created_at=t1
        )
        self._make_validation(gen_1, status="valid", can_proceed=True)

        self._make_job_with_execution(
            status="completed", execution_id=exec_2, created_at=t2,
        )
        gen_2, ver_2 = self._make_generation_with_execution(
            status="success", execution_id=exec_2, provider="mock-b", version_number=2, created_at=t2
        )
        self._make_validation(gen_2, status="valid", can_proceed=True)
        self.db.commit()

        response = self._get()
        self.assertEqual(response.status_code, 200, response.text)
        data = response.json()
        self.assertEqual(data["overall_status"], "success")
        self.assertEqual(data["job_status"], "completed")
        # Attempt 2's data must be selected, not Attempt 1's.
        self.assertEqual(data["draft_version_id"], str(ver_2.id))
        self.assertEqual(data["draft_version_number"], 2)
        self.assertEqual(data["provider_modes"].get("generation"), "mock-b")
        self.assertTrue(data["can_proceed_to_doctor_review"])

    def test_queued_retry_no_current_execution_does_not_expose_older_draft(self):
        """A queued retry (execution_id cleared) must not expose an older
        draft from a previous execution as current."""
        exec_1 = uuid4()
        t1 = datetime(2026, 1, 1, 12, 0, 0, tzinfo=timezone.utc)
        t2 = datetime(2026, 1, 2, 12, 0, 0, tzinfo=timezone.utc)

        # Attempt 1: completed with draft.
        self._make_job_with_execution(status="completed", execution_id=exec_1, created_at=t1)
        gen_1, ver_1 = self._make_generation_with_execution(
            status="success", execution_id=exec_1, version_number=1, created_at=t1
        )
        self._make_validation(gen_1, status="valid", can_proceed=True)

        # Retry: job re-queued, execution_id cleared. No new generation yet.
        self._make_job_with_execution(
            status="queued", execution_id=None, created_at=t2,
        )
        self.db.commit()

        response = self._get()
        self.assertEqual(response.status_code, 200, response.text)
        data = response.json()
        self.assertEqual(data["overall_status"], "queued")
        self.assertEqual(data["job_status"], "queued")
        # No current execution: must not expose Attempt 1's draft as current.
        self.assertFalse(data["draft_exists"])
        self.assertIsNone(data["draft_version_id"])
        self.assertFalse(data["can_proceed_to_doctor_review"])

    def test_missing_correlation_on_new_execution(self):
        """A new execution UUID with no correlated records must not silently
        substitute an older generation or draft."""
        exec_1 = uuid4()
        exec_2 = uuid4()
        t1 = datetime(2026, 1, 1, 12, 0, 0, tzinfo=timezone.utc)
        t2 = datetime(2026, 1, 2, 12, 0, 0, tzinfo=timezone.utc)

        # Attempt 1: completed with draft.
        self._make_job_with_execution(status="completed", execution_id=exec_1, created_at=t1)
        gen_1, ver_1 = self._make_generation_with_execution(
            status="success", execution_id=exec_1, version_number=1, created_at=t1
        )
        self._make_validation(gen_1, status="valid", can_proceed=True)

        # Attempt 2: job exists with execution_id, but no records persisted yet.
        self._make_job_with_execution(
            status="running", execution_id=exec_2, created_at=t2,
        )
        self.db.commit()

        response = self._get()
        self.assertEqual(response.status_code, 200, response.text)
        data = response.json()
        self.assertEqual(data["overall_status"], "running")
        # No records for execution 2: must not fall back to execution 1's draft.
        self.assertFalse(data["draft_exists"])
        self.assertIsNone(data["draft_version_id"])

    def test_legacy_pre_migration_compatibility(self):
        """Pre-migration records (execution_id IS NULL) are NOT exposed through
        this endpoint. NULL execution_id is ambiguous and cannot be reliably
        distinguished from new uncorrelated records, so no legacy fallback is
        performed. A historical draft must never be presented as current."""
        # Create records without execution_id (simulating pre-migration data).
        gen, ver = self._make_generation(status="success", version_number=1)
        self._make_validation(gen, status="valid", can_proceed=True)
        self.db.commit()

        response = self._get()
        self.assertEqual(response.status_code, 200, response.text)
        data = response.json()
        # No job exists and no correlated execution exists: no draft exposed.
        self.assertEqual(data["overall_status"], "not_started")
        self.assertIsNone(data["job_status"])
        self.assertFalse(data["draft_exists"])
        self.assertIsNone(data["draft_version_id"])
        self.assertFalse(data["can_proceed_to_doctor_review"])
        self.assertEqual(data["stage_statuses"]["build_context"], "not_started")

    def test_historical_null_records_plus_new_queued_job_no_draft_exposed(self):
        """Historical NULL-execution GenerationRun/DraftVersion + a new queued
        job with NULL execution_id must not expose the historical draft as
        current."""
        exec_hist = uuid4()
        t_hist = datetime(2026, 1, 1, 12, 0, 0, tzinfo=timezone.utc)
        t_now = datetime(2026, 1, 2, 12, 0, 0, tzinfo=timezone.utc)

        # Historical pre-migration records (NULL execution_id).
        hist_gen = GenerationRun(
            tenant_id=self.tenant.id, encounter_id=self.encounter.id,
            status="success", provider="mock", model="mock-v1",
            execution_id=None,
        )
        hist_gen.created_at = t_hist
        self.db.add(hist_gen)
        self.db.flush()
        hist_ver = DraftVersion(
            tenant_id=self.tenant.id, encounter_id=self.encounter.id,
            generation_id=hist_gen.id, version_number=1, status="draft",
        )
        self.db.add(hist_ver)
        self.db.flush()

        # New queued job with NULL execution_id (not yet claimed).
        self._make_job_with_execution(
            status="queued", execution_id=None, created_at=t_now,
        )
        self.db.commit()

        response = self._get()
        self.assertEqual(response.status_code, 200, response.text)
        data = response.json()
        self.assertEqual(data["overall_status"], "queued")
        self.assertEqual(data["job_status"], "queued")
        # Historical draft must NOT be exposed as current.
        self.assertFalse(data["draft_exists"])
        self.assertIsNone(data["draft_version_id"])
        self.assertFalse(data["can_proceed_to_doctor_review"])
        self.assertFalse(data["pdf_eligible"])
        self.assertEqual(data["stage_statuses"]["extract_documents"], "waiting")
        self.assertEqual(data["stage_statuses"]["normalize"], "waiting")
        self.assertEqual(data["stage_statuses"]["generate"], "waiting")
        self.assertEqual(data["stage_statuses"]["transcribe_audio"], "not_applicable")

    def test_historical_null_records_plus_retried_queued_job_no_draft_exposed(self):
        """Historical NULL-execution records + a retried queued job (execution_id
        cleared) must not expose the historical draft as current."""
        exec_hist = uuid4()
        t_hist = datetime(2026, 1, 1, 12, 0, 0, tzinfo=timezone.utc)
        t_now = datetime(2026, 1, 2, 12, 0, 0, tzinfo=timezone.utc)

        # Historical pre-migration records (NULL execution_id).
        hist_gen = GenerationRun(
            tenant_id=self.tenant.id, encounter_id=self.encounter.id,
            status="success", provider="mock", model="mock-v1",
            execution_id=None,
        )
        hist_gen.created_at = t_hist
        self.db.add(hist_gen)
        self.db.flush()
        hist_ver = DraftVersion(
            tenant_id=self.tenant.id, encounter_id=self.encounter.id,
            generation_id=hist_gen.id, version_number=1, status="draft",
        )
        self.db.add(hist_ver)
        self.db.flush()

        # Retried job: execution_id cleared, status queued.
        self._make_job_with_execution(
            status="queued", execution_id=None, created_at=t_now,
        )
        self.db.commit()

        response = self._get()
        self.assertEqual(response.status_code, 200, response.text)
        data = response.json()
        self.assertEqual(data["overall_status"], "queued")
        self.assertEqual(data["job_status"], "queued")
        # Historical draft must NOT be exposed as current.
        self.assertFalse(data["draft_exists"])
        self.assertIsNone(data["draft_version_id"])
        self.assertFalse(data["can_proceed_to_doctor_review"])
        self.assertFalse(data["pdf_eligible"])

    def test_direct_process_encounter_null_execution_not_legacy(self):
        """Records created by a direct process_encounter() call (NULL execution_id)
        are not treated as legacy. No fallback exposes them without a correlated
        execution."""
        # Simulate direct process_encounter() output: NULL-execution records,
        # no ProcessingJob at all.
        gen = GenerationRun(
            tenant_id=self.tenant.id, encounter_id=self.encounter.id,
            status="success", provider="mock", model="mock-v1",
            execution_id=None,
        )
        self.db.add(gen)
        self.db.flush()
        ver = DraftVersion(
            tenant_id=self.tenant.id, encounter_id=self.encounter.id,
            generation_id=gen.id, version_number=1, status="draft",
        )
        self.db.add(ver)
        self.db.flush()
        vr = ValidationResult(
            tenant_id=self.tenant.id, encounter_id=self.encounter.id,
            generation_run_id=gen.id, status="valid",
            can_proceed_to_review=True, summary="validation summary",
            issues=[],
        )
        self.db.add(vr)
        self.db.commit()

        response = self._get()
        self.assertEqual(response.status_code, 200, response.text)
        data = response.json()
        # No job exists: no records exposed, even though NULL-execution
        # records exist for this encounter.
        self.assertEqual(data["overall_status"], "not_started")
        self.assertFalse(data["draft_exists"])
        self.assertFalse(data["can_proceed_to_doctor_review"])

    def test_missing_execution_correlation_not_review_eligible(self):
        """When no correlated execution exists, can_proceed_to_doctor_review
        is False regardless of any NULL-execution records present."""
        # NULL-execution generation + validation present, but no job.
        gen = GenerationRun(
            tenant_id=self.tenant.id, encounter_id=self.encounter.id,
            status="success", provider="mock", model="mock-v1",
            execution_id=None,
        )
        self.db.add(gen)
        self.db.flush()
        ver = DraftVersion(
            tenant_id=self.tenant.id, encounter_id=self.encounter.id,
            generation_id=gen.id, version_number=1, status="draft",
        )
        self.db.add(ver)
        self.db.flush()
        vr = ValidationResult(
            tenant_id=self.tenant.id, encounter_id=self.encounter.id,
            generation_run_id=gen.id, status="valid",
            can_proceed_to_review=True, summary="validation summary",
            issues=[],
        )
        self.db.add(vr)
        self.db.commit()

        response = self._get()
        self.assertEqual(response.status_code, 200, response.text)
        data = response.json()
        self.assertFalse(data["can_proceed_to_doctor_review"])
        self.assertFalse(data["draft_exists"])

    def test_initiated_vs_completed_doctor_review(self):
        """doctor_review_completed requires a final decision (approved/rejected),
        not mere initiation (requested_changes)."""
        gen, ver = self._make_generation(status="success", version_number=1)
        self._make_validation(gen, status="valid", can_proceed=True)
        self.db.commit()

        # Initiated review (requested_changes) is not completed.
        self.db.add(DoctorReview(
            tenant_id=self.tenant.id, encounter_id=self.encounter.id,
            draft_version_id=ver.id, reviewer_user_id=self.doctor.id,
            decision="requested_changes", comments=None,
        ))
        self.db.commit()

        response = self._get()
        self.assertEqual(response.status_code, 200, response.text)
        data = response.json()
        self.assertFalse(data["doctor_review_completed"])

        # Update the review to approved — now completed.
        review = self.db.query(DoctorReview).one()
        review.decision = "approved"
        review.comments = None
        self.db.commit()

        response = self._get()
        self.assertEqual(response.status_code, 200, response.text)
        data = response.json()
        self.assertTrue(data["doctor_review_completed"])

    def test_build_context_status_accuracy(self):
        """build_context reflects actual job state, not merely job existence."""
        # No job → not_started
        response = self._get()
        data = response.json()
        self.assertEqual(data["stage_statuses"]["build_context"], "not_started")

        # Queued job → waiting until the worker starts
        self._make_job_with_execution(status="queued")
        self.db.commit()
        response = self._get()
        data = response.json()
        self.assertEqual(data["stage_statuses"]["build_context"], "waiting")

        # Running job → running
        self.db.query(ProcessingJob).delete()
        self._make_job_with_execution(status="running")
        self.db.commit()
        response = self._get()
        data = response.json()
        self.assertEqual(data["stage_statuses"]["build_context"], "running")

        # Completed job → success
        self.db.query(ProcessingJob).delete()
        self._make_job_with_execution(status="completed")
        self.db.commit()
        response = self._get()
        data = response.json()
        self.assertEqual(data["stage_statuses"]["build_context"], "success")

    def test_review_eligibility_during_transient_states(self):
        """Clinical findings do not block a completed draft from doctor review."""
        # Queued: not eligible
        self._make_job_with_execution(status="queued")
        self.db.commit()
        response = self._get()
        data = response.json()
        self.assertFalse(data["can_proceed_to_doctor_review"])

        # Running: not eligible
        self.db.query(ProcessingJob).delete()
        self._make_job_with_execution(status="running")
        self.db.commit()
        response = self._get()
        data = response.json()
        self.assertFalse(data["can_proceed_to_doctor_review"])

        # Failed: not eligible
        self.db.query(ProcessingJob).delete()
        self._make_job_with_execution(status="failed")
        self.db.commit()
        response = self._get()
        data = response.json()
        self.assertFalse(data["can_proceed_to_doctor_review"])

        # Successful completed draft: eligible
        self.db.query(ProcessingJob).delete()
        exec_id = uuid4()
        self._make_job_with_execution(status="completed", execution_id=exec_id)
        gen, ver = self._make_generation_with_execution(
            status="success", execution_id=exec_id, version_number=1
        )
        self._make_validation(gen, status="valid", can_proceed=True)
        self.db.commit()
        response = self._get()
        data = response.json()
        self.assertTrue(data["can_proceed_to_doctor_review"])

        # Partial validation: eligible for doctor review, with findings retained.
        self.db.query(ProcessingJob).delete()
        self.db.query(GenerationRun).delete()
        self.db.query(DraftVersion).delete()
        self.db.query(ValidationResult).delete()
        exec_id2 = uuid4()
        self._make_job_with_execution(status="completed", execution_id=exec_id2)
        gen2, ver2 = self._make_generation_with_execution(
            status="success", execution_id=exec_id2, version_number=2
        )
        self._make_validation(gen2, status="warnings", can_proceed=False)
        self.db.commit()
        response = self._get()
        data = response.json()
        self.assertEqual(data["overall_status"], "partial")
        self.assertTrue(data["can_proceed_to_doctor_review"])
        self.assertFalse(data["validation_can_proceed_to_review"])


class DoctorReviewDraftCheckpointTests(unittest.TestCase):
    """Regression tests for Save to Draft in the Doctor Approval phase."""

    def setUp(self):
        self.engine = create_engine(
            "sqlite://",
            connect_args={"check_same_thread": False},
            poolclass=StaticPool,
        )

        @event.listens_for(self.engine, "connect")
        def enable_foreign_keys(connection, _record):
            cursor = connection.cursor()
            cursor.execute("PRAGMA foreign_keys=ON")
            cursor.close()

        Base.metadata.create_all(self.engine)
        self.db = Session(self.engine)

        self.tenant = Tenant(name="Draft Hospital", status="active", timezone="Asia/Kolkata")
        self.doctor = User(
            username="dr.draft", email="doctor.draft@example.invalid",
            status="active", email_verified=True,
        )
        self.db.add_all([self.tenant, self.doctor])
        self.db.flush()
        self.db.add(
            TenantMembership(tenant_id=self.tenant.id, user_id=self.doctor.id, role="doctor", status="active")
        )
        self.patient = Patient(
            tenant_id=self.tenant.id, owner_user_id=self.doctor.id,
            patient_code="PT-DRAFT", name="Draft Patient", phone="+919876543210",
        )
        self.db.add(self.patient)
        self.db.flush()
        self.encounter = Encounter(
            tenant_id=self.tenant.id, patient_id=self.patient.id,
            encounter_number="ENC-DRAFT-1", created_by_user_id=self.doctor.id,
        )
        self.db.add(self.encounter)
        self.db.flush()
        self.summary = DischargeSummary(
            tenant_id=self.tenant.id, patient_id=self.patient.id,
            encounter_id=self.encounter.id, template_type="standard",
            status="in_review", created_by_user_id=self.doctor.id, updated_by_user_id=self.doctor.id,
        )
        self.db.add(self.summary)
        self.db.commit()

        self.staff = User(
            username="staff.draft", email="staff.draft@example.invalid",
            status="active", email_verified=True,
        )
        self.db.add(self.staff)
        self.db.flush()
        self.db.add(
            TenantMembership(tenant_id=self.tenant.id, user_id=self.staff.id, role="medical_staff", status="active")
        )

        self.admin = User(
            username="admin.draft", email="admin.draft@example.invalid",
            status="active", email_verified=True,
        )
        self.db.add(self.admin)
        self.db.flush()
        self.db.add(
            TenantMembership(tenant_id=self.tenant.id, user_id=self.admin.id, role="hospital_admin", status="active")
        )

        self.identity = AuthenticatedUser(self.doctor, AuthSession(user_id=self.doctor.id, token_hash="e" * 64), False)

        def db_dependency():
            yield self.db

        def identity_dependency():
            return self.identity

        self._old_overrides = app.dependency_overrides.copy()
        app.dependency_overrides[get_db] = db_dependency
        app.dependency_overrides[get_authenticated_user] = identity_dependency
        self.client = TestClient(app)

    def tearDown(self):
        app.dependency_overrides.clear()
        app.dependency_overrides.update(self._old_overrides)
        self.db.close()
        Base.metadata.drop_all(self.engine)
        self.engine.dispose()

    def test_save_as_draft_in_doctor_approval_phase_returns_confirmed_checkpoint(self):
        exec_id = uuid4()
        nr = NormalizationRun(
            tenant_id=self.tenant.id,
            encounter_id=self.encounter.id,
            execution_id=exec_id,
            provider="mock",
            model="mock-model",
            status="success",
            normalized_data={"diagnoses": [{"name": {"value": "Pneumonia"}}]},
            source_references=["doc-1#p1"],
            warnings=["Minor lab omission"],
            errors=[],
        )
        gen = GenerationRun(
            tenant_id=self.tenant.id,
            encounter_id=self.encounter.id,
            execution_id=exec_id,
            provider="mock",
            model="mock-model",
            status="success",
            draft_sections={"diagnosis": {"title": "Diagnosis", "text": "Pneumonia"}},
        )
        self.db.add_all([nr, gen])
        self.db.flush()
        draft_ver = DraftVersion(
            tenant_id=self.tenant.id,
            encounter_id=self.encounter.id,
            generation_id=gen.id,
            version_number=1,
            status="in_review",
            content={
                "schema_version": "1.0",
                "status": "draft",
                "requires_clinician_review": True,
                "sections": {"diagnosis": {"title": "Diagnosis", "text": "Pneumonia"}},
                "global_warnings": [],
            },
            source_references=["doc-1#p1"],
        )
        self.db.add(draft_ver)
        self.db.commit()

        response = self.client.post(
            f"/v1/encounters/{self.encounter.id}/doctor-review/draft",
            json={},
            headers={"Origin": "http://localhost:3000"},
        )
        self.assertEqual(response.status_code, 200, response.text)
        data = response.json()
        self.assertEqual(data["encounter_id"], str(self.encounter.id))
        self.assertEqual(data["normalized_status"], "success")
        self.assertTrue(data["has_clinical_data"])
        self.assertTrue(data["normalization_available"])
        self.assertEqual(data["source_references"], ["doc-1#p1"])
        self.assertEqual(data["warnings"], ["Minor lab omission"])
        self.assertEqual(data["errors"], [])

        self.db.refresh(self.summary)
        self.db.refresh(draft_ver)
        self.assertEqual(self.summary.status, "draft")
        self.assertEqual(draft_ver.status, "draft")
        self.assertTrue(draft_ver.content["requires_clinician_review"])

    def test_medical_staff_can_save_draft(self):
        """medical_staff can save and reopen the persisted draft from Saved Drafts."""
        exec_id = uuid4()
        nr = NormalizationRun(
            tenant_id=self.tenant.id,
            encounter_id=self.encounter.id,
            execution_id=exec_id,
            provider="mock",
            model="mock-model",
            status="success",
            normalized_data={"diagnoses": [{"name": {"value": "Pneumonia"}}]},
            source_references=["doc-1#p1"],
            warnings=["Minor lab omission"],
            errors=[],
        )
        gen = GenerationRun(
            tenant_id=self.tenant.id,
            encounter_id=self.encounter.id,
            execution_id=exec_id,
            provider="mock",
            model="mock-model",
            status="success",
            draft_sections={"diagnosis": {"title": "Diagnosis", "text": "Pneumonia"}},
        )
        self.db.add_all([nr, gen])
        self.db.flush()
        self.db.add_all([
            ProcessingJob(
                tenant_id=self.tenant.id,
                encounter_id=self.encounter.id,
                job_type="discharge_summary_generation",
                status="completed",
                execution_id=exec_id,
            ),
            ValidationResult(
                tenant_id=self.tenant.id,
                encounter_id=self.encounter.id,
                generation_run_id=gen.id,
                status="valid",
                can_proceed_to_review=True,
                summary="Validation passed",
                issues=[],
            ),
        ])
        self.db.commit()

        self.identity = AuthenticatedUser(
            self.staff,
            AuthSession(user_id=self.staff.id, token_hash="s" * 64),
            False,
        )
        response = self.client.post(
            f"/v1/encounters/{self.encounter.id}/doctor-review/draft",
            json={},
            headers={"Origin": "http://localhost:3000"},
        )
        self.assertEqual(response.status_code, 200, response.text)
        data = response.json()
        self.assertEqual(data["encounter_id"], str(self.encounter.id))
        self.assertEqual(data["normalized_status"], "success")
        self.assertTrue(data["has_clinical_data"])
        self.assertTrue(data["normalization_available"])
        self.assertEqual(data["source_references"], ["doc-1#p1"])
        self.assertEqual(data["warnings"], ["Minor lab omission"])
        self.assertEqual(data["errors"], [])

        self.db.refresh(self.summary)
        self.assertEqual(self.summary.status, "draft")
        saved_version = self.db.scalar(
            select(DraftVersion).where(
                DraftVersion.tenant_id == self.tenant.id,
                DraftVersion.encounter_id == self.encounter.id,
                DraftVersion.generation_id == gen.id,
            )
        )
        self.assertIsNotNone(saved_version)
        self.assertEqual(saved_version.status, "draft")
        self.assertEqual(saved_version.content["sections"]["diagnosis"]["text"], "Pneumonia")

        # The same persisted records must satisfy the Saved Drafts page's
        # pipeline-status and draft-detail requirements.
        pipeline_response = self.client.get(
            f"/v1/encounters/{self.encounter.id}/pipeline-status"
        )
        self.assertEqual(pipeline_response.status_code, 200, pipeline_response.text)
        pipeline = pipeline_response.json()
        self.assertTrue(pipeline["draft_exists"])
        self.assertTrue(pipeline["can_proceed_to_doctor_review"])
        self.assertEqual(pipeline["draft_version_id"], str(saved_version.id))

        details_response = self.client.get(
            f"/v1/encounters/{self.encounter.id}/draft",
            params={"draft_version_id": str(saved_version.id), "execution_id": str(exec_id)},
        )
        self.assertEqual(details_response.status_code, 200, details_response.text)
        details = details_response.json()
        self.assertEqual(details["summary_status"], "draft")
        self.assertTrue(details["requires_clinician_review"])
        self.assertEqual(details["sections"]["diagnosis"]["text"], "Pneumonia")

        drafts_response = self.client.get("/v1/encounters/drafts")
        self.assertEqual(drafts_response.status_code, 200, drafts_response.text)
        self.assertIn(str(self.encounter.id), [row["id"] for row in drafts_response.json()])

        # Repeated saves update the same generation's draft and still record
        # a separate successful checkpoint event for each confirmed click.
        repeated_save = self.client.post(
            f"/v1/encounters/{self.encounter.id}/doctor-review/draft",
            json={},
            headers={"Origin": "http://localhost:3000"},
        )
        self.assertEqual(repeated_save.status_code, 200, repeated_save.text)
        self.assertEqual(
            self.db.scalar(
                select(DraftVersion.id).where(
                    DraftVersion.tenant_id == self.tenant.id,
                    DraftVersion.encounter_id == self.encounter.id,
                    DraftVersion.generation_id == gen.id,
                )
            ),
            saved_version.id,
        )

        events = self.db.scalars(
            select(AuditEvent).where(
                AuditEvent.tenant_id == self.tenant.id,
                AuditEvent.resource_id == self.encounter.id,
                AuditEvent.action == "encounter.ai_summary.draft.save_checkpoint",
                AuditEvent.outcome == "success",
            )
        ).all()
        self.assertEqual(len(events), 2)

    def test_hospital_admin_can_save_draft(self):
        """hospital_admin role should be able to save drafts during doctor approval phase."""
        exec_id = uuid4()
        nr = NormalizationRun(
            tenant_id=self.tenant.id,
            encounter_id=self.encounter.id,
            execution_id=exec_id,
            provider="mock",
            model="mock-model",
            status="success",
            normalized_data={"diagnoses": [{"name": {"value": "Pneumonia"}}]},
            source_references=["doc-1#p1"],
            warnings=["Minor lab omission"],
            errors=[],
        )
        gen = GenerationRun(
            tenant_id=self.tenant.id,
            encounter_id=self.encounter.id,
            execution_id=exec_id,
            provider="mock",
            model="mock-model",
            status="success",
            draft_sections={"diagnosis": {"title": "Diagnosis", "text": "Pneumonia"}},
        )
        self.db.add_all([nr, gen])
        self.db.flush()

        # Switch identity to hospital_admin
        self.identity = AuthenticatedUser(self.admin, AuthSession(user_id=self.admin.id, token_hash="a" * 64), False)

        response = self.client.post(
            f"/v1/encounters/{self.encounter.id}/doctor-review/draft",
            json={},
            headers={"Origin": "http://localhost:3000"},
        )
        self.assertEqual(response.status_code, 200, response.text)
        data = response.json()
        self.assertEqual(data["encounter_id"], str(self.encounter.id))
        self.assertEqual(data["normalized_status"], "success")
        self.assertTrue(data["has_clinical_data"])
        self.assertTrue(data["normalization_available"])
        self.assertEqual(data["source_references"], ["doc-1#p1"])
        self.assertEqual(data["warnings"], ["Minor lab omission"])
        self.assertEqual(data["errors"], [])

        self.db.refresh(self.summary)
        self.assertEqual(self.summary.status, "draft")

    def test_unauthorized_role_rejected_when_saving_draft(self):
        """user without active tenant membership should be rejected when trying to save draft."""
        # Create a user without any tenant membership
        from app.models import TenantMembership

        orphan = User(
            username="orphan.draft", email="orphan.draft@example.invalid",
            status="active", email_verified=True,
        )
        self.db.add(orphan)
        self.db.flush()

        # Switch identity to orphan (no membership)
        self.identity = AuthenticatedUser(orphan, AuthSession(user_id=orphan.id, token_hash="o" * 64), False)

        response = self.client.post(
            f"/v1/encounters/{self.encounter.id}/doctor-review/draft",
            json={},
            headers={"Origin": "http://localhost:3000"},
        )
        # Orphan has no tenant membership, should get 404 (tenant not found) or similar
        self.assertIn(response.status_code, (403, 404), f"Expected 403 or 404, got {response.status_code}: {response.text}")

    def test_save_as_draft_rejects_failed_normalization(self):
        nr = NormalizationRun(
            tenant_id=self.tenant.id,
            encounter_id=self.encounter.id,
            provider="mock",
            model="mock-model",
            status="error",
            normalized_data=None,
            errors=["Normalization failed"],
        )
        self.db.add(nr)
        self.db.commit()

        response = self.client.post(
            f"/v1/encounters/{self.encounter.id}/doctor-review/draft",
            json={},
            headers={"Origin": "http://localhost:3000"},
        )
        self.assertEqual(response.status_code, 400)
        self.assertIn("clinical normalization failed", response.json()["detail"].lower())

    def test_get_doctor_review_checkpoint_reads_persisted_normalization_run(self):
        nr = NormalizationRun(
            tenant_id=self.tenant.id,
            encounter_id=self.encounter.id,
            provider="mock",
            model="mock-model",
            status="partial",
            normalized_data={"medications": [{"name": {"value": "Amoxicillin"}}]},
            source_references=["doc-2#p1"],
            warnings=[],
            errors=[],
        )
        self.db.add(nr)
        self.db.commit()

        response = self.client.get(
            f"/v1/encounters/{self.encounter.id}/doctor-review/checkpoint",
        )
        self.assertEqual(response.status_code, 200, response.text)
        data = response.json()
        self.assertEqual(data["encounter_id"], str(self.encounter.id))
        self.assertEqual(data["normalized_status"], "partial")
        self.assertTrue(data["has_clinical_data"])
        self.assertTrue(data["normalization_available"])
        self.assertEqual(data["source_references"], ["doc-2#p1"])


if __name__ == "__main__":
    unittest.main()
