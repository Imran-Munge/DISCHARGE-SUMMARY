import unittest
from uuid import uuid4
from unittest.mock import patch

from fastapi import HTTPException, Response
from sqlalchemy import create_engine, event, select
from sqlalchemy.orm import Session
from starlette.requests import Request

from app.api.encounters import create_encounter, get_encounter, list_patient_encounters, update_encounter, delete_encounter, delete_all_drafts, list_drafts
from app.api.patients import list_patients
from app.api.uploads import create_upload, delete_upload, download_upload, list_encounter_uploads, upload_content
from app.core.authz import AuthenticatedUser
from app.db.base import Base
from app.models import AuthSession, DischargeSummary, Encounter, Patient, Tenant, TenantMembership, UploadObject, User
from app.schemas.auth import UploadCreateRequest
from app.schemas.encounters import DoctorReviewDecisionRequest, EncounterCreate, EncounterUpdate
from app.services.storage import InvalidUpload, StorageUnavailable
import asyncio
import base64
import hashlib


class EncounterWorkflowTests(unittest.TestCase):
    def test_doctor_review_decision_request_uses_api_contract(self) -> None:
        self.assertEqual(DoctorReviewDecisionRequest(decision="approved").decision, "approved")
        self.assertEqual(DoctorReviewDecisionRequest(decision="rejected", comments="Needs correction").comments, "Needs correction")
        self.assertEqual(DoctorReviewDecisionRequest(decision="requested_changes").decision, "requested_changes")
        with self.assertRaises(Exception):
            DoctorReviewDecisionRequest(decision="approve")
        with self.assertRaises(Exception):
            DoctorReviewDecisionRequest(decision="approved", unexpected=True)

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

    def test_patient_list_includes_encounter_flags_without_per_patient_requests(self) -> None:
        with Session(self.engine) as db:
            tenant, user, patient, identity = self.workspace(db)
            create_encounter(EncounterCreate(patient_id=patient.id), identity, db)
            other_patient = Patient(
                tenant_id=tenant.id,
                owner_user_id=user.id,
                patient_code=f"PT-{uuid4().hex[:10].upper()}",
                name="No Encounter Patient",
                phone="+919876543211",
            )
            db.add(other_patient)
            db.commit()

            patient_rows = {row.id: row for row in list_patients(identity, db)}
            self.assertTrue(patient_rows[patient.id].has_active_encounter)
            self.assertTrue(patient_rows[patient.id].has_summary)
            self.assertTrue(patient_rows[patient.id].has_draft)
            self.assertFalse(patient_rows[other_patient.id].has_active_encounter)
            self.assertFalse(patient_rows[other_patient.id].has_summary)
            self.assertFalse(patient_rows[other_patient.id].has_draft)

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


if __name__ == "__main__":
    unittest.main()
