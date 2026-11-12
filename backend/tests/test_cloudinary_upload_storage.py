import base64
import hashlib
import unittest
from unittest.mock import patch
from uuid import uuid4

from app.services.cloudinary_upload_storage import CloudinaryUploadStorage
from app.services.storage import InvalidUpload, StorageUnavailable


class CloudinaryUploadStorageTests(unittest.TestCase):
    def setUp(self):
        self.body = b"%PDF-1.7 synthetic"
        self.checksum = base64.b64encode(hashlib.sha256(self.body).digest()).decode("ascii")

    def test_upload_uses_authenticated_raw_resource_and_returns_asset_identifier(self):
        with patch("app.services.cloudinary_upload_storage.settings") as config, \
             patch("app.services.cloudinary_upload_storage.cloudinary.config"), \
             patch("app.services.cloudinary_upload_storage.cloudinary.uploader.upload", return_value={
                 "asset_id": "asset-1", "type": "authenticated", "resource_type": "raw",
             }) as upload:
            config.CLOUDINARY_CLOUD_NAME = "cloud"
            config.CLOUDINARY_API_KEY = "key"
            config.CLOUDINARY_API_SECRET = "secret"
            config.UPLOAD_MAX_BYTES = 1024
            adapter = CloudinaryUploadStorage()
            asset_id = adapter.store(uuid4(), uuid4(), "application/pdf", len(self.body), self.checksum, self.body)
        self.assertEqual(asset_id, "asset-1")
        self.assertEqual(upload.call_args.kwargs["resource_type"], "raw")
        self.assertEqual(upload.call_args.kwargs["type"], "authenticated")

    def test_invalid_signature_and_checksum_are_rejected(self):
        with patch("app.services.cloudinary_upload_storage.settings.UPLOAD_MAX_BYTES", 1024):
            with self.assertRaises(InvalidUpload):
                CloudinaryUploadStorage.validate("application/pdf", len(self.body), self.checksum, b"not pdf")
            with self.assertRaises(InvalidUpload):
                CloudinaryUploadStorage.validate("application/pdf", len(self.body), "A" * 44, self.body)

    def test_missing_cloudinary_settings_report_storage_unavailable(self):
        with patch("app.services.cloudinary_upload_storage.settings") as config:
            config.CLOUDINARY_CLOUD_NAME = ""
            config.CLOUDINARY_API_KEY = ""
            config.CLOUDINARY_API_SECRET = ""
            with self.assertRaises(StorageUnavailable):
                CloudinaryUploadStorage()

    def test_authenticated_retrieval_uses_short_lived_private_download(self):
        result = {"asset_id": "asset-1", "public_id": "discharge-uploads/t/u", "format": "pdf",
                  "type": "authenticated", "resource_type": "raw"}
        response = unittest.mock.MagicMock()
        response.headers = {}
        response.iter_content.return_value = [self.body]
        response.__enter__.return_value = response
        response.raise_for_status.return_value = None
        with patch("app.services.cloudinary_upload_storage.settings") as config, \
             patch("app.services.cloudinary_upload_storage.cloudinary.config"), \
             patch("app.services.cloudinary_upload_storage.cloudinary.api.resource_by_asset_id", return_value=result), \
             patch("app.services.cloudinary_upload_storage.cloudinary.utils.private_download_url", return_value="https://signed.invalid/temporary") as signing, \
             patch("app.services.cloudinary_upload_storage.requests.get", return_value=response) as get:
            config.CLOUDINARY_CLOUD_NAME = "cloud"
            config.CLOUDINARY_API_KEY = "key"
            config.CLOUDINARY_API_SECRET = "secret"
            config.UPLOAD_MAX_BYTES = 1024
            body = CloudinaryUploadStorage().read_private_object("asset-1", "application/pdf")
        self.assertEqual(body, self.body)
        self.assertEqual(signing.call_args.kwargs["type"], "authenticated")
        self.assertEqual(signing.call_args.kwargs["resource_type"], "raw")
        self.assertEqual(get.call_args.args[0], "https://signed.invalid/temporary")


if __name__ == "__main__":
    unittest.main()
