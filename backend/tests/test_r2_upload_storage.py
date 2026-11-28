import base64
import hashlib
import io
import unittest
from unittest.mock import MagicMock, patch
from uuid import uuid4

from app.core.config import settings
from app.services.r2_storage import R2Storage, is_r2_configured
from app.services.storage import InvalidUpload, StorageUnavailable
from app.services.storage_factory import get_storage


class R2UploadStorageTests(unittest.TestCase):
    def setUp(self):
        self.body = b"%PDF-1.7 synthetic"
        self.checksum = base64.b64encode(hashlib.sha256(self.body).digest()).decode("ascii")
        self.tenant_id, self.upload_id = uuid4(), uuid4()
        self.key = f"discharge-uploads/{self.tenant_id}/quarantine/{self.upload_id}"
        self.storage = R2Storage.__new__(R2Storage)
        self.storage.bucket = "test-bucket"
        self.storage.client = MagicMock()

    def test_upload_grant_uses_tenant_quarantine_key_and_declared_checksum(self):
        self.storage.client.generate_presigned_url.return_value = "https://signed.invalid/upload"
        grant = self.storage.create_upload_grant(
            self.tenant_id, self.upload_id, "application/pdf", len(self.body), self.checksum,
        )

        self.assertEqual(grant.storage_key, self.key)
        self.assertEqual(grant.url, "https://signed.invalid/upload")
        self.assertEqual(grant.headers["x-amz-checksum-sha256"], self.checksum)
        self.storage.client.generate_presigned_url.assert_called_once()
        self.assertEqual(self.storage.client.generate_presigned_url.call_args.args[0], "put_object")

    def test_uploaded_signature_and_checksum_are_validated(self):
        self.storage.client.head_object.return_value = {
            "ContentLength": len(self.body),
            "ContentType": "application/pdf",
            "ChecksumSHA256": self.checksum,
        }
        self.storage.client.get_object.return_value = {"Body": io.BytesIO(self.body)}
        self.storage.verify_uploaded_object(self.key, "application/pdf", len(self.body), self.checksum)

        self.storage.client.head_object.return_value["ChecksumSHA256"] = "A" * 44
        with self.assertRaises(InvalidUpload):
            self.storage.verify_uploaded_object(self.key, "application/pdf", len(self.body), self.checksum)

    def test_uploaded_invalid_file_signature_is_rejected(self):
        invalid_body = b"not a PDF"
        invalid_checksum = base64.b64encode(hashlib.sha256(invalid_body).digest()).decode("ascii")
        self.storage.client.head_object.return_value = {
            "ContentLength": len(invalid_body),
            "ContentType": "application/pdf",
            "ChecksumSHA256": invalid_checksum,
        }
        self.storage.client.get_object.return_value = {"Body": io.BytesIO(invalid_body)}
        with self.assertRaises(InvalidUpload):
            self.storage.verify_uploaded_object(
                self.key, "application/pdf", len(invalid_body), invalid_checksum,
            )

    def test_missing_r2_configuration_fails_closed(self):
        with patch.object(settings, "CLOUDFLARE_R2_ACCOUNT_ID", ""), \
             patch.object(settings, "CLOUDFLARE_R2_ACCESS_KEY_ID", ""), \
             patch.object(settings, "CLOUDFLARE_R2_SECRET_ACCESS_KEY", ""), \
             patch.object(settings, "CLOUDFLARE_R2_BUCKET_NAME", ""):
            self.assertFalse(is_r2_configured())
            with self.assertRaises(StorageUnavailable):
                R2Storage()

    def test_placeholder_configuration_fails_clearly_in_storage_factory(self):
        with patch.object(settings, "CLOUDFLARE_R2_ACCOUNT_ID", "your_account_id"):
            with self.assertRaisesRegex(StorageUnavailable, "R2 storage is not configured"):
                get_storage()

    def test_private_retrieval_uses_signed_get_and_returns_bytes(self):
        response = MagicMock()
        response.__enter__.return_value = response
        response.iter_content.return_value = [self.body]
        response.raise_for_status.return_value = None
        self.storage.client.generate_presigned_url.return_value = "https://signed.invalid/download"

        with patch("requests.get", return_value=response) as get:
            body = self.storage.read_private_object(self.key.replace("/quarantine/", "/"), "application/pdf", self.tenant_id)

        self.assertEqual(body, self.body)
        self.assertEqual(get.call_args.args[0], "https://signed.invalid/download")
        self.assertEqual(self.storage.client.generate_presigned_url.call_args.kwargs["ExpiresIn"], settings.UPLOAD_URL_TTL_SECONDS)


if __name__ == "__main__":
    unittest.main()
