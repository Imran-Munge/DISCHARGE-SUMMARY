import asyncio
import io
import unittest
from uuid import uuid4
from unittest.mock import MagicMock, patch

from fastapi import HTTPException
from sqlalchemy import create_engine, event
from sqlalchemy.orm import Session
from starlette.datastructures import Headers, UploadFile

from app.api.patients import delete_patient_photo, get_patient_photo, list_patients, upload_patient_photo
from app.core.config import settings
from app.core.authz import AuthenticatedUser
from app.db.base import Base
from app.models import AuthSession, Patient, Tenant, TenantMembership, User
from app.services.patient_photo_storage import CloudinaryPatientPhotoStorage, PATIENT_PHOTO_MAX_BYTES
from app.services.storage import StorageUnavailable


PNG = b"\x89PNG\r\n\x1a\nsynthetic image bytes"


class PatientPhotoTests(unittest.TestCase):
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

    def workspace(self, db, name="Hospital", active=True):
        tenant = Tenant(name=name, status="active")
        user = User(username=name.lower(), email=f"{name.lower()}@example.invalid", status="active", email_verified=True)
        db.add_all([tenant, user])
        db.flush()
        if active:
            db.add(TenantMembership(tenant_id=tenant.id, user_id=user.id, role="doctor", status="active"))
        patient = Patient(tenant_id=tenant.id, owner_user_id=user.id,
                          patient_code=f"PT-{uuid4().hex[:10].upper()}", name="Synthetic Patient", phone="+919876543210")
        db.add(patient)
        db.commit()
        return tenant, patient, AuthenticatedUser(user, AuthSession(user_id=user.id, token_hash="x" * 64), False)

    def upload(self, content=PNG, content_type="image/png"):
        return UploadFile(io.BytesIO(content), filename="patient.png", headers=Headers({"content-type": content_type}))

    def test_valid_upload_retrieval_and_list_exposes_only_api_path(self):
        with Session(self.engine) as db:
            _tenant, patient, identity = self.workspace(db)
            with patch("app.api.patients.CloudinaryPatientPhotoStorage") as storage:
                storage.return_value.store_patient_photo.side_effect = lambda _tenant, _patient, content_type, body: (
                    CloudinaryPatientPhotoStorage.validate_patient_photo(content_type, body) or "private/internal-secret-asset-id"
                )
                result = asyncio.run(upload_patient_photo(patient.id, self.upload(), None, identity, db))
                self.assertTrue(result.photo_url.startswith(f"/v1/patients/{patient.id}/photo?v="))
                self.assertNotIn("internal-secret", str(result.model_dump()))
                storage.return_value.read_private_object.return_value = (PNG, "image/png")
                image = get_patient_photo(patient.id, identity, db)
                self.assertEqual(image.body, PNG)
                self.assertEqual(image.headers["cache-control"], "private, max-age=300, must-revalidate")
                self.assertIn("etag", image.headers)
                unchanged = get_patient_photo(patient.id, identity, db, image.headers["etag"])
                self.assertEqual(unchanged.status_code, 304)
                self.assertEqual(unchanged.headers["etag"], image.headers["etag"])
                storage.return_value.read_private_object.assert_called_once_with("private/internal-secret-asset-id")

    def test_invalid_signature_and_mime_are_rejected(self):
        with Session(self.engine) as db:
            _tenant, patient, identity = self.workspace(db)
            with patch("app.api.patients.CloudinaryPatientPhotoStorage") as storage:
                storage.return_value.store_patient_photo.side_effect = lambda _tenant, _patient, content_type, body: CloudinaryPatientPhotoStorage.validate_patient_photo(content_type, body)
                with self.assertRaises(HTTPException) as mismatch:
                    asyncio.run(upload_patient_photo(patient.id, self.upload(b"not png"), None, identity, db))
                self.assertEqual(mismatch.exception.status_code, 422)
                with self.assertRaises(HTTPException) as unsupported:
                    asyncio.run(upload_patient_photo(patient.id, self.upload(b"gif", "image/gif"), None, identity, db))
                self.assertEqual(unsupported.exception.status_code, 422)
                with self.assertRaises(HTTPException) as oversized:
                    asyncio.run(upload_patient_photo(patient.id, self.upload(b"x" * (PATIENT_PHOTO_MAX_BYTES + 1)), None, identity, db))
                self.assertEqual(oversized.exception.status_code, 413)
                storage.return_value.store_patient_photo.assert_called_once()

    def test_no_membership_and_cross_tenant_cannot_read_or_change_photo(self):
        with Session(self.engine) as db:
            _tenant, patient, _identity = self.workspace(db)
            _other_tenant, _other_patient, outsider = self.workspace(db, "Other Hospital")
            with self.assertRaises(HTTPException) as denied:
                get_patient_photo(patient.id, outsider, db)
            self.assertEqual(denied.exception.status_code, 404)
            with patch("app.api.patients.CloudinaryPatientPhotoStorage") as storage:
                with self.assertRaises(HTTPException) as denied_upload:
                    asyncio.run(upload_patient_photo(patient.id, self.upload(), None, outsider, db))
                self.assertEqual(denied_upload.exception.status_code, 404)
                with self.assertRaises(HTTPException) as denied_delete:
                    delete_patient_photo(patient.id, None, outsider, db)
                self.assertEqual(denied_delete.exception.status_code, 404)
                storage.return_value.store_patient_photo.assert_not_called()
                storage.return_value.delete_private_object.assert_not_called()
            inactive_tenant, inactive_patient, inactive_identity = self.workspace(db, "Inactive Hospital", active=False)
            with self.assertRaises(HTTPException) as no_membership:
                get_patient_photo(inactive_patient.id, inactive_identity, db)
            self.assertEqual(no_membership.exception.status_code, 403)

    def test_replacement_removal_and_missing_photo_behavior(self):
        with Session(self.engine) as db:
            _tenant, patient, identity = self.workspace(db)
            with self.assertRaises(HTTPException) as missing:
                get_patient_photo(patient.id, identity, db)
            self.assertEqual(missing.exception.status_code, 404)
            self.assertIsNone(list_patients(identity, db)[0].photo_url)
            with patch("app.api.patients.CloudinaryPatientPhotoStorage") as storage:
                storage.return_value.store_patient_photo.side_effect = ["asset-one", "asset-two"]
                asyncio.run(upload_patient_photo(patient.id, self.upload(), None, identity, db))
                asyncio.run(upload_patient_photo(patient.id, self.upload(), None, identity, db))
                storage.return_value.delete_private_object.assert_called_once_with("asset-one")
                delete_patient_photo(patient.id, None, identity, db)
                self.assertIsNone(db.get(Patient, patient.id).photo_asset_id)
                storage.return_value.delete_private_object.assert_any_call("asset-two")
                self.assertIsNone(list_patients(identity, db)[0].photo_url)


class CloudinaryPatientPhotoStorageTests(unittest.TestCase):
    def storage(self):
        self.cloud_config = patch("app.services.patient_photo_storage.cloudinary.config")
        self.cloud_config.start()
        self.addCleanup(self.cloud_config.stop)
        for name, value in (
            ("CLOUDINARY_CLOUD_NAME", "test-cloud"),
            ("CLOUDINARY_API_KEY", "test-api-key"),
            ("CLOUDINARY_API_SECRET", "test-api-secret"),
        ):
            patcher = patch.object(settings, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        return CloudinaryPatientPhotoStorage()

    def test_upload_uses_authenticated_asset_type_and_returns_asset_id(self):
        storage = self.storage()
        with patch("app.services.patient_photo_storage.cloudinary.uploader.upload", return_value={
            "asset_id": "cloudinary-asset-id", "type": "authenticated",
        }) as upload:
            result = storage.store_patient_photo(uuid4(), uuid4(), "image/png", PNG)

        self.assertEqual(result, "cloudinary-asset-id")
        self.assertEqual(upload.call_args.kwargs["type"], "authenticated")
        self.assertEqual(upload.call_args.kwargs["resource_type"], "image")
        self.assertEqual(upload.call_args.kwargs["transformation"], {
            "width": 512, "height": 512, "crop": "limit", "quality": "auto:good",
        })

    def test_retrieval_uses_short_lived_authenticated_download_and_validates_bytes(self):
        storage = self.storage()
        response = MagicMock()
        response.__enter__.return_value = response
        response.headers = {"Content-Length": str(len(PNG))}
        response.iter_content.return_value = [PNG]
        with (
            patch("app.services.patient_photo_storage.cloudinary.api.resource_by_asset_id", return_value={
                "asset_id": "cloudinary-asset-id", "public_id": "patient-photos/random",
                "format": "png", "resource_type": "image", "type": "authenticated",
            }),
            patch("app.services.patient_photo_storage.cloudinary.utils.private_download_url", return_value="https://signed.invalid/temporary") as signed_url,
            patch("app.services.patient_photo_storage.requests.get", return_value=response) as download,
        ):
            body, content_type = storage.read_private_object("cloudinary-asset-id")

        self.assertEqual((body, content_type), (PNG, "image/png"))
        self.assertEqual(signed_url.call_args.kwargs["type"], "authenticated")
        self.assertGreaterEqual(signed_url.call_args.kwargs["expires_at"], 1)
        self.assertEqual(download.call_args.args[0], "https://signed.invalid/temporary")

    def test_delete_targets_the_immutable_asset_id(self):
        storage = self.storage()
        with patch("app.services.patient_photo_storage.cloudinary.api.delete_resources_by_asset_ids", return_value={
            "deleted": {"asset-public-id": "deleted"},
        }) as delete:
            storage.delete_private_object("cloudinary-asset-id")
        delete.assert_called_once_with(["cloudinary-asset-id"], invalidate=True)

    def test_retrieval_rejects_an_asset_that_is_not_authenticated(self):
        storage = self.storage()
        with (
            patch("app.services.patient_photo_storage.cloudinary.api.resource_by_asset_id", return_value={
                "asset_id": "cloudinary-asset-id", "public_id": "patient-photos/random",
                "format": "png", "resource_type": "image", "type": "upload",
            }),
            patch("app.services.patient_photo_storage.cloudinary.utils.private_download_url") as signed_url,
            self.assertRaises(StorageUnavailable),
        ):
            storage.read_private_object("cloudinary-asset-id")
        signed_url.assert_not_called()
if __name__ == "__main__":
    unittest.main()
