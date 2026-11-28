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
from app.core.authz import AuthenticatedUser
from app.db.base import Base
from app.models import AuthSession, Patient, Tenant, TenantMembership, User
from app.services.storage import InvalidUpload, StorageUnavailable
from app.services.r2_storage import R2Storage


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
            with (
                patch("app.api.patients.validate_patient_photo", side_effect=R2Storage.validate_patient_photo),
                patch("app.api.patients.store_patient_photo", return_value="private/internal-secret-asset-id"),
                patch("app.api.patients.read_patient_photo", return_value=(PNG, "image/png")),
                patch("app.api.patients.delete_patient_photo") as mock_delete,
            ):
                result = asyncio.run(upload_patient_photo(patient.id, self.upload(), None, identity, db))
                self.assertEqual(result.photo_url, f"/v1/patients/{patient.id}/photo")
                self.assertNotIn("internal-secret", str(result.model_dump()))
                image = get_patient_photo(patient.id, identity, db)
                self.assertEqual(image.body, PNG)
                self.assertEqual(image.headers["cache-control"], "private, no-cache, must-revalidate")
                self.assertIn("etag", image.headers)
                unchanged = get_patient_photo(patient.id, identity, db, image.headers["etag"])
                self.assertEqual(unchanged.status_code, 304)
                self.assertEqual(unchanged.headers["etag"], image.headers["etag"])
                from app.api.patients import read_patient_photo
                read_patient_photo.assert_called_once_with("private/internal-secret-asset-id", patient.tenant_id)

    def test_patient_photo_api_uses_mocked_r2_for_private_upload_and_retrieval(self):
        from PIL import Image
        image = Image.new("RGB", (12, 9), color="blue")
        image_data = io.BytesIO()
        image.save(image_data, format="PNG")
        body = image_data.getvalue()

        with Session(self.engine) as db:
            tenant, patient, identity = self.workspace(db)
            storage = R2Storage.__new__(R2Storage)
            storage.bucket = "mock-private-bucket"
            storage.client = MagicMock()
            storage.client.head_object.return_value = {"ContentType": "image/png"}
            storage.client.generate_presigned_url.return_value = "https://r2.invalid/private-photo"
            response = MagicMock()
            response.__enter__.return_value = response
            response.headers = {"Content-Length": str(len(body))}
            response.iter_content.return_value = [body]
            response.raise_for_status.return_value = None

            with patch("app.services.storage_factory.get_storage", return_value=storage), \
                 patch("requests.get", return_value=response) as photo_get:
                result = asyncio.run(upload_patient_photo(
                    patient.id, UploadFile(io.BytesIO(body), filename="synthetic.png", headers=Headers({"content-type": "image/png"})),
                    None, identity, db,
                ))
                self.assertTrue(result.photo_url.endswith(f"/patients/{patient.id}/photo"))
                image_response = get_patient_photo(patient.id, identity, db)

            self.assertEqual(image_response.body, body)
            self.assertTrue(db.get(Patient, patient.id).photo_asset_id.startswith(f"patient-photos/{tenant.id}/{patient.id}/"))
            put = storage.client.put_object.call_args.kwargs
            self.assertEqual(put["Bucket"], "mock-private-bucket")
            self.assertEqual(put["ContentType"], "image/png")
            self.assertNotIn("ACL", put)
            self.assertEqual(photo_get.call_args.args[0], "https://r2.invalid/private-photo")
            self.assertEqual(storage.client.generate_presigned_url.call_args.kwargs["ExpiresIn"], 60)

            _other_tenant, _other_patient, outsider = self.workspace(db, "Other Hospital")
            with self.assertRaises(HTTPException) as denied:
                get_patient_photo(patient.id, outsider, db)
            self.assertEqual(denied.exception.status_code, 404)
            self.assertEqual(storage.client.head_object.call_count, 1)


    def test_no_membership_and_cross_tenant_cannot_read_or_change_photo(self):
        with Session(self.engine) as db:
            _tenant, patient, _identity = self.workspace(db)
            _other_tenant, _other_patient, outsider = self.workspace(db, "Other Hospital")
            with self.assertRaises(HTTPException) as denied:
                get_patient_photo(patient.id, outsider, db)
            self.assertEqual(denied.exception.status_code, 404)
            with (
                patch("app.api.patients.validate_patient_photo", side_effect=R2Storage.validate_patient_photo),
                patch("app.api.patients.store_patient_photo") as mock_store,
                patch("app.api.patients.delete_patient_photo") as mock_delete,
            ):
                with self.assertRaises(HTTPException) as denied_upload:
                    asyncio.run(upload_patient_photo(patient.id, self.upload(), None, outsider, db))
                self.assertEqual(denied_upload.exception.status_code, 404)
                with self.assertRaises(HTTPException) as denied_delete:
                    delete_patient_photo(patient.id, None, outsider, db)
                self.assertEqual(denied_delete.exception.status_code, 404)
                mock_store.assert_not_called()
                mock_delete.assert_not_called()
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
            with (
                patch("app.api.patients.validate_patient_photo", side_effect=R2Storage.validate_patient_photo),
                patch("app.api.patients.store_patient_photo", side_effect=["asset-one", "asset-two"]),
                patch("app.api.patients.read_patient_photo", return_value=(PNG, "image/png")),
                patch("app.api.patients.get_patient_photo_storage") as mock_storage,
                patch("app.api.patients.delete_patient_photo") as mock_delete,
            ):
                mock_storage.return_value.delete_private_object_photo = MagicMock()

                asyncio.run(upload_patient_photo(patient.id, self.upload(), None, identity, db))
                asyncio.run(upload_patient_photo(patient.id, self.upload(), None, identity, db))
                mock_storage.return_value.delete_private_object_photo.assert_called_once_with("asset-one", patient.tenant_id)
                delete_patient_photo(patient.id, None, identity, db)
                self.assertIsNone(db.get(Patient, patient.id).photo_asset_id)
                mock_delete.assert_called_once_with("asset-two", patient.tenant_id)
                self.assertIsNone(list_patients(identity, db)[0].photo_url)


class R2PatientPhotoStorageTests(unittest.TestCase):
    def setUp(self):
        self.storage = R2Storage.__new__(R2Storage)
        self.storage.bucket = "test-bucket"
        self.storage.client = MagicMock()
        self.tenant_id, self.patient_id = uuid4(), uuid4()

    def test_upload_validates_and_writes_tenant_scoped_object(self):
        from PIL import Image
        image = Image.new("RGB", (8, 8), color="green")
        output = io.BytesIO()
        image.save(output, format="PNG")
        body = output.getvalue()

        key = self.storage.store_patient_photo(self.tenant_id, self.patient_id, "image/png", body)

        self.assertTrue(key.startswith(f"patient-photos/{self.tenant_id}/{self.patient_id}/"))
        self.storage.client.put_object.assert_called_once()
        self.assertEqual(self.storage.client.put_object.call_args.kwargs["Bucket"], "test-bucket")
        self.assertEqual(self.storage.client.put_object.call_args.kwargs["Key"], key)
        with self.assertRaises(InvalidUpload):
            self.storage.store_patient_photo(self.tenant_id, self.patient_id, "image/png", b"invalid")

    def test_retrieval_downloads_and_validates_private_object(self):
        response = MagicMock()
        response.__enter__.return_value = response
        response.headers = {"Content-Length": str(len(PNG))}
        response.iter_content.return_value = [PNG]
        key = f"patient-photos/{self.tenant_id}/{self.patient_id}/hash"
        self.storage.client.head_object.return_value = {"ContentType": "image/png"}
        self.storage.client.generate_presigned_url.return_value = "https://signed.invalid/photo"
        with patch("requests.get", return_value=response) as get:
            self.assertEqual(self.storage.read_private_object_photo(key, self.tenant_id), (PNG, "image/png"))
        self.assertEqual(get.call_args.args[0], "https://signed.invalid/photo")
        self.assertEqual(self.storage.client.generate_presigned_url.call_args.kwargs["ExpiresIn"], 60)

    def test_delete_and_tenant_isolation(self):
        key = f"patient-photos/{self.tenant_id}/{self.patient_id}/hash"
        self.storage.delete_private_object_photo(key, self.tenant_id)
        self.storage.client.delete_object.assert_called_once_with(Bucket="test-bucket", Key=key)
        with self.assertRaises(StorageUnavailable):
            self.storage.read_private_object_photo(key, uuid4())
        with self.assertRaises(StorageUnavailable):
            self.storage.delete_private_object_photo(key, uuid4())
        self.storage.client.head_object.assert_not_called()

    def test_r2_failures_are_reported_as_storage_unavailable(self):
        from botocore.exceptions import ClientError
        from PIL import Image
        image = Image.new("RGB", (8, 8), color="green")
        output = io.BytesIO()
        image.save(output, format="PNG")
        valid_png = output.getvalue()
        key = f"patient-photos/{self.tenant_id}/{self.patient_id}/hash"
        self.storage.client.put_object.side_effect = ClientError({"Error": {"Code": "InternalError"}}, "PutObject")
        with self.assertRaises(StorageUnavailable):
            self.storage.store_patient_photo(self.tenant_id, self.patient_id, "image/png", valid_png)
        self.storage.client.put_object.assert_called_once()
        self.storage.client.head_object.side_effect = ClientError({"Error": {"Code": "NoSuchKey"}}, "HeadObject")
        with self.assertRaises(StorageUnavailable):
            self.storage.read_private_object_photo(key, self.tenant_id)
        self.storage.client.delete_object.side_effect = ClientError({"Error": {"Code": "InternalError"}}, "DeleteObject")
        with self.assertRaises(StorageUnavailable):
            self.storage.delete_private_object_photo(key, self.tenant_id)
if __name__ == "__main__":
    unittest.main()
