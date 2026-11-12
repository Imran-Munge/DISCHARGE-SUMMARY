import unittest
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
    Patient,
    Tenant,
    TenantMembership,
    UploadObject,
    User,
)
from app.schemas.auth import UploadCreateRequest
from app.schemas.encounters import EncounterCreate, EncounterUpdate
from app.services.storage import InvalidUpload, StorageUnavailable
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
            with patch("app.api.uploads.CloudinaryUploadStorage"):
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

    def test_cloudinary_upload_is_tenant_scoped_and_content_is_validated_before_quarantine(self) -> None:
        with Session(self.engine) as db:
            tenant, _user, patient, identity = self.workspace(db)
            encounter = create_encounter(EncounterCreate(patient_id=patient.id), identity, db)
            body = b"%PDF-1.7 synthetic pdf"
            checksum = base64.b64encode(hashlib.sha256(body).digest()).decode("ascii")
            payload = UploadCreateRequest(content_type="application/pdf", size_bytes=len(body), checksum_sha256=checksum,
                                          encounter_id=encounter.id, original_filename="note.pdf")
            with patch("app.api.uploads.CloudinaryUploadStorage") as cloudinary_storage:
                upload = create_upload(tenant.id, payload, self.request(), Response(), None, identity, db)
                cloudinary_storage.return_value.store.return_value = "asset-private-1"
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
                self.assertEqual(persisted.storage_key, "asset-private-1")

            other_tenant, _other_user, _other_patient, other_identity = self.workspace(db, "Other Tenant")
            request = Request({"type": "http", "asgi": {"version": "3.0"}, "http_version": "1.1",
                "method": "PUT", "scheme": "http", "path": "/content", "raw_path": b"/content",
                "query_string": b"", "root_path": "", "headers": [], "client": ("test", 1), "server": ("test", 80)})
            with self.assertRaises(HTTPException) as denied:
                asyncio.run(upload_content(other_tenant.id, upload.upload_id, request, None, other_identity, db))
            self.assertEqual(denied.exception.status_code, 404)

    def test_cloudinary_unavailable_is_reported_and_invalid_content_is_rejected(self) -> None:
        with Session(self.engine) as db:
            tenant, _user, patient, identity = self.workspace(db)
            encounter = create_encounter(EncounterCreate(patient_id=patient.id), identity, db)
            payload = UploadCreateRequest(content_type="application/pdf", size_bytes=7,
                checksum_sha256=base64.b64encode(hashlib.sha256(b"%PDF-1").digest()).decode("ascii"),
                encounter_id=encounter.id, original_filename="note.pdf")
            with patch("app.api.uploads.CloudinaryUploadStorage", side_effect=StorageUnavailable()):
                with self.assertRaises(HTTPException) as unavailable:
                    create_upload(tenant.id, payload, self.request(), Response(), None, identity, db)
            self.assertEqual(unavailable.exception.status_code, 503)

            with patch("app.api.uploads.CloudinaryUploadStorage") as storage:
                created = create_upload(tenant.id, payload, self.request(), Response(), None, identity, db)
                storage.return_value.store.side_effect = InvalidUpload("File content does not match PDF type")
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
                original_filename="private.pdf", storage_key="cloudinary-asset-id", content_type="application/pdf",
                expected_bytes=len(body), checksum_sha256=checksum, status="clean")
            db.add(upload)
            db.commit()
            with patch("app.api.uploads.CloudinaryUploadStorage") as storage:
                storage.return_value.read_private_object.return_value = body
                downloaded = download_upload(tenant.id, upload.id, self.request(), Response(), identity, db)
            self.assertEqual(downloaded.body, body)
            self.assertEqual(downloaded.headers["cache-control"], "no-store")
            self.assertNotIn("cloudinary", downloaded.headers.get("content-disposition", "").lower())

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
            with patch("app.api.uploads.CloudinaryUploadStorage") as storage:
                deleted = delete_upload(tenant.id, upload.id, self.request(), None, identity, db)
            self.assertEqual(deleted.status_code, 204)
            storage.return_value.delete.assert_called_once_with("asset-id-to-delete", "application/pdf")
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
                original_filename="test.pdf", storage_key="asset-key", content_type="application/pdf",
                expected_bytes=10, checksum_sha256="A" * 43 + "=", status="clean"
            )
            db.add(upload)
            db.commit()
            upload_id = upload.id

            # Delete the draft encounter
            delete_encounter(encounter_id, identity, db)

            # Verify upload is deleted
            self.assertIsNone(db.get(UploadObject, upload_id))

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

            result = delete_all_drafts(identity, db)
            self.assertEqual(result["deleted_count"], 2)

            self.assertIsNone(db.get(UploadObject, upload1.id))
            self.assertIsNone(db.get(UploadObject, upload2.id))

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
            status="success", provider="mock", model="mock-v1",
        )
        self.db.add(self.generation)
        self.db.flush()
        self.draft_version = DraftVersion(
            tenant_id=self.tenant.id, encounter_id=self.encounter.id,
            generation_id=self.generation.id, version_number=1,
            status="draft",
        )
        self.db.add(self.draft_version)
        self.db.flush()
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
        return self.client.patch(
            self._url(encounter_id),
            json=json_body,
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
        response = self._patch("approved")
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json()["summary"]["status"], "approved")
        summary = self._refresh_summary()
        self.assertEqual(summary.status, "approved")
        review = self._latest_review()
        self.assertEqual(review.decision, "approved")
        self.assertIsNone(review.comments)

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


if __name__ == "__main__":
    unittest.main()
