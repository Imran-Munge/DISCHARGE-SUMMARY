"""Security tests for R2 storage adapter.

These tests verify tenant isolation, presigned URL security,
encryption enforcement, and file signature validation.
"""

from __future__ import annotations

import base64
import hashlib
import io
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch
from uuid import UUID, uuid4

import boto3
from botocore.config import Config
from botocore.exceptions import ClientError
from PIL import Image

from app.core.config import Settings, settings
from app.services.r2_storage import (
    R2Storage,
    _resize_image_if_needed,
    _verify_tenant_in_key,
    is_r2_configured,
)
from app.services.storage import InvalidUpload, StorageUnavailable


TENANT_ID = uuid4()
OTHER_TENANT_ID = uuid4()
UPLOAD_ID = uuid4()


class TestR2StorageInitialization(unittest.TestCase):
    """Tests for R2 storage initialization and configuration."""

    def test_settings_load_backend_env_independent_of_working_directory(self):
        expected_env_file = Path(__file__).resolve().parents[1] / ".env"
        self.assertEqual(Settings.model_config["env_file"], expected_env_file)

    def test_missing_config_raises_unavailable(self):
        """R2Storage raises StorageUnavailable when config is missing."""
        with patch.object(settings, "CLOUDFLARE_R2_ACCOUNT_ID", ""), \
             patch.object(settings, "CLOUDFLARE_R2_ACCESS_KEY_ID", "key"), \
             patch.object(settings, "CLOUDFLARE_R2_SECRET_ACCESS_KEY", "secret"), \
             patch.object(settings, "CLOUDFLARE_R2_BUCKET_NAME", "bucket"), \
             patch.object(settings, "CLOUDFLARE_R2_ENDPOINT_URL", ""):
            with self.assertRaises(StorageUnavailable):
                R2Storage()

    def test_account_id_is_derived_from_configured_r2_endpoint(self):
        endpoint = "https://account-123.r2.cloudflarestorage.com"
        with patch.object(settings, "CLOUDFLARE_R2_ACCOUNT_ID", ""), \
             patch.object(settings, "CLOUDFLARE_R2_ACCESS_KEY_ID", "access-id"), \
             patch.object(settings, "CLOUDFLARE_R2_SECRET_ACCESS_KEY", "secret-value"), \
             patch.object(settings, "CLOUDFLARE_R2_BUCKET_NAME", "discharge-summary-storage"), \
             patch.object(settings, "CLOUDFLARE_R2_ENDPOINT_URL", endpoint), \
             patch("app.services.r2_storage.boto3.client") as boto_client:
            storage = R2Storage()
            self.assertTrue(is_r2_configured())

        self.assertEqual(storage.account_id, "account-123")
        self.assertEqual(boto_client.call_args.kwargs["endpoint_url"], endpoint)

    def test_mismatched_account_and_endpoint_fail_closed(self):
        with patch.object(settings, "CLOUDFLARE_R2_ACCOUNT_ID", "account-one"), \
             patch.object(settings, "CLOUDFLARE_R2_ACCESS_KEY_ID", "access-id"), \
             patch.object(settings, "CLOUDFLARE_R2_SECRET_ACCESS_KEY", "secret-value"), \
             patch.object(settings, "CLOUDFLARE_R2_BUCKET_NAME", "discharge-summary-storage"), \
             patch.object(
                 settings,
                 "CLOUDFLARE_R2_ENDPOINT_URL",
                 "https://account-two.r2.cloudflarestorage.com",
             ), \
             patch("app.services.r2_storage.boto3.client") as boto_client:
            self.assertFalse(is_r2_configured())
            with self.assertRaises(StorageUnavailable):
                R2Storage()
        boto_client.assert_not_called()

    def test_placeholder_values_rejected(self):
        """Placeholder values in config are rejected by is_r2_configured."""
        from app.services.r2_storage import is_r2_configured
        with patch.object(settings, "CLOUDFLARE_R2_ACCOUNT_ID", "your_account_id"), \
             patch.object(settings, "CLOUDFLARE_R2_ACCESS_KEY_ID", "key"), \
             patch.object(settings, "CLOUDFLARE_R2_SECRET_ACCESS_KEY", "secret"), \
             patch.object(settings, "CLOUDFLARE_R2_BUCKET_NAME", "bucket"):
            self.assertFalse(is_r2_configured())


class TestTenantKeyVerification(unittest.TestCase):
    """Tests for tenant-scoped key verification."""

    def test_verify_tenant_in_key_valid(self):
        """Valid tenant key passes verification."""
        key = f"discharge-uploads/{TENANT_ID}/quarantine/{UPLOAD_ID}"
        _verify_tenant_in_key(TENANT_ID, key, "discharge-uploads")

    def test_verify_tenant_in_key_cross_tenant_fails(self):
        """Cross-tenant key fails verification."""
        key = f"discharge-uploads/{OTHER_TENANT_ID}/quarantine/{UPLOAD_ID}"
        with self.assertRaises(StorageUnavailable):
            _verify_tenant_in_key(TENANT_ID, key, "discharge-uploads")

    def test_verify_tenant_in_key_invalid_prefix_fails(self):
        """Wrong prefix fails verification."""
        key = f"other-prefix/{TENANT_ID}/quarantine/{UPLOAD_ID}"
        with self.assertRaises(StorageUnavailable):
            _verify_tenant_in_key(TENANT_ID, key, "discharge-uploads")

    def test_verify_tenant_in_key_patient_photos(self):
        """Patient photo keys also verified."""
        key = f"patient-photos/{TENANT_ID}/{UPLOAD_ID}/hash"
        _verify_tenant_in_key(TENANT_ID, key, "patient-photos")

    def test_verify_tenant_in_key_pdfs(self):
        """PDF keys also verified."""
        key = f"generated-pdfs/{TENANT_ID}/{UPLOAD_ID}"
        _verify_tenant_in_key(TENANT_ID, key, "generated-pdfs")


class TestPrivateDocumentDeletion(unittest.TestCase):
    def setUp(self):
        self.mock_client = MagicMock()
        self.storage = R2Storage.__new__(R2Storage)
        self.storage.bucket = "test-bucket"
        self.storage.client = self.mock_client

    def test_pdf_read_rejects_another_tenant_key(self):
        key = f"generated-pdfs/{OTHER_TENANT_ID}/{UPLOAD_ID}/versions/{uuid4()}"
        with self.assertRaises(StorageUnavailable):
            self.storage.read_pdf(key, TENANT_ID)
        self.mock_client.get_object.assert_not_called()

    def test_pdf_read_returns_bytes_and_closes_private_object(self):
        body = MagicMock()
        body.read.return_value = b"%PDF-1.7 synthetic"
        self.mock_client.get_object.return_value = {"Body": body}
        key = f"generated-pdfs/{TENANT_ID}/{UPLOAD_ID}/versions/{uuid4()}"

        result = self.storage.read_pdf(key, TENANT_ID)

        self.assertEqual(result, b"%PDF-1.7 synthetic")
        self.mock_client.get_object.assert_called_once_with(Bucket="test-bucket", Key=key)
        body.close.assert_called_once_with()

    def test_pdf_deletion_rejects_another_tenant_key(self):
        key = f"generated-pdfs/{OTHER_TENANT_ID}/{UPLOAD_ID}"
        with self.assertRaises(StorageUnavailable):
            self.storage.delete_pdf(key, TENANT_ID)
        self.mock_client.delete_object.assert_not_called()

    def test_word_deletion_rejects_another_tenant_key(self):
        key = f"generated-words/{OTHER_TENANT_ID}/{UPLOAD_ID}/versions/{uuid4()}"
        with self.assertRaises(StorageUnavailable):
            self.storage.delete_word(key, TENANT_ID)
        self.mock_client.delete_object.assert_not_called()

    def test_private_documents_can_be_deleted_for_their_tenant(self):
        pdf_key = f"generated-pdfs/{TENANT_ID}/{UPLOAD_ID}"
        word_key = f"generated-words/{TENANT_ID}/{UPLOAD_ID}/versions/{uuid4()}"

        self.storage.delete_pdf(pdf_key, TENANT_ID)
        self.storage.delete_word(word_key, TENANT_ID)

        self.assertEqual(self.mock_client.delete_object.call_count, 2)


class TestPresignedURLSecurity(unittest.TestCase):
    """Tests for presigned URL generation security properties."""

    def setUp(self):
        self.mock_client = MagicMock()
        self.storage = R2Storage.__new__(R2Storage)
        self.storage.bucket = "test-bucket"
        self.storage.client = self.mock_client

    def test_create_upload_grant_returns_url_and_headers(self):
        """create_upload_grant returns URL and required headers."""
        grant = self.storage.create_upload_grant(
            tenant_id=TENANT_ID,
            upload_id=UPLOAD_ID,
            content_type="application/pdf",
            size_bytes=1024,
            checksum_sha256="a" * 44,
        )
        self.assertIsNotNone(grant.url)
        self.assertEqual(grant.headers["Content-Type"], "application/pdf")
        self.assertEqual(grant.headers["x-amz-checksum-sha256"], "a" * 44)
        self.assertNotIn("x-amz-server-side-encryption", grant.headers)

    def test_create_upload_grant_no_sse_kms_headers(self):
        """Presigned URL headers do not contain SSE-KMS parameters."""
        grant = self.storage.create_upload_grant(
            tenant_id=TENANT_ID,
            upload_id=UPLOAD_ID,
            content_type="application/pdf",
            size_bytes=1024,
            checksum_sha256="a" * 44,
        )
        # No SSE-KMS in headers
        self.assertNotIn("x-amz-server-side-encryption", grant.headers)
        self.assertNotIn("x-amz-server-side-encryption-aws-kms-key-id", grant.headers)

    def test_create_upload_grant_uses_quarantine_prefix(self):
        """Upload grant uses quarantine prefix for tenant isolation."""
        grant = self.storage.create_upload_grant(
            tenant_id=TENANT_ID,
            upload_id=UPLOAD_ID,
            content_type="application/pdf",
            size_bytes=1024,
            checksum_sha256="a" * 44,
        )
        self.assertIn(f"{TENANT_ID}/quarantine/", grant.storage_key)

    def test_create_download_url_has_expiration(self):
        """Download URLs have correct expiration."""
        self.mock_client.generate_presigned_url.return_value = "https://signed.url"
        url = self.storage.create_download_url(
            storage_key=f"discharge-uploads/{TENANT_ID}/final/{UPLOAD_ID}",
            tenant_id=TENANT_ID,
            expires_in=60,
        )
        self.assertEqual(url, "https://signed.url")
        # Verify expires_in passed to boto3
        call_args = self.mock_client.generate_presigned_url.call_args
        self.assertEqual(call_args.kwargs["ExpiresIn"], 60)

    def test_create_pdf_download_url_has_expiration(self):
        """PDF download URLs have correct expiration."""
        self.mock_client.generate_presigned_url.return_value = "https://signed.url"
        url = self.storage.create_pdf_download_url(
            object_key=f"generated-pdfs/{TENANT_ID}/{UPLOAD_ID}",
            tenant_id=TENANT_ID,
        )
        self.assertEqual(url, "https://signed.url")
        self.assertEqual(self.mock_client.generate_presigned_url.call_args.kwargs["ExpiresIn"], 60)

    def test_store_pdf_writes_private_tenant_scoped_object(self):
        pdf_bytes = b"%PDF-1.7 synthetic"
        key = self.storage.store_pdf(TENANT_ID, UPLOAD_ID, pdf_bytes)

        self.assertEqual(key, f"generated-pdfs/{TENANT_ID}/{UPLOAD_ID}")
        self.mock_client.put_object.assert_called_once_with(
            Bucket="test-bucket", Key=key, Body=pdf_bytes, ContentType="application/pdf",
        )

    def test_store_pdf_uses_draft_version_scoped_private_key(self):
        pdf_bytes = b"%PDF-1.7 approved version"
        version_id = uuid4()
        key = self.storage.store_pdf(TENANT_ID, UPLOAD_ID, pdf_bytes, draft_version_id=version_id)

        self.assertEqual(key, f"generated-pdfs/{TENANT_ID}/{UPLOAD_ID}/versions/{version_id}")
        self.mock_client.put_object.assert_called_once_with(
            Bucket="test-bucket", Key=key, Body=pdf_bytes, ContentType="application/pdf",
        )


class TestEncryptionEnforcement(unittest.TestCase):
    """Tests for encryption enforcement (R2 uses SSE-S3 by default)."""

    def test_put_object_no_sse_kms(self):
        """put_object calls don't include SSE-KMS parameters."""
        mock_client = MagicMock()
        storage = R2Storage.__new__(R2Storage)
        storage.bucket = "test-bucket"
        storage.client = mock_client

        # Create a valid PNG image
        img = Image.new("RGB", (100, 100), color="red")
        buf = io.BytesIO()
        img.save(buf, format="PNG")
        body = buf.getvalue()

        storage.store_patient_photo(
            tenant_id=TENANT_ID,
            patient_id=UPLOAD_ID,
            content_type="image/png",
            body=body,
        )

        call_kwargs = mock_client.put_object.call_args.kwargs
        self.assertNotIn("ServerSideEncryption", call_kwargs)
        self.assertNotIn("SSEKMSKeyId", call_kwargs)

    def test_copy_object_no_sse_kms(self):
        """copy_object calls don't include SSE-KMS parameters."""
        mock_client = MagicMock()
        storage = R2Storage.__new__(R2Storage)
        storage.bucket = "test-bucket"
        storage.client = mock_client

        # Mock head_object for verification after copy
        storage.client.head_object.return_value = {"ContentLength": 1024}

        storage.finalize_upload(
            storage_key=f"discharge-uploads/{TENANT_ID}/quarantine/{UPLOAD_ID}",
            tenant_id=TENANT_ID,
        )

        call_kwargs = mock_client.copy_object.call_args.kwargs
        self.assertNotIn("ServerSideEncryption", call_kwargs)
        self.assertNotIn("SSEKMSKeyId", call_kwargs)


class TestFileSignatureValidation(unittest.TestCase):
    """Tests for file signature validation integration."""

    def test_validate_patient_photo_jpeg(self):
        """JPEG signature validated correctly."""
        body = b"\xff\xd8\xff" + b"x" * 100
        R2Storage.validate_patient_photo("image/jpeg", body)  # Should not raise

    def test_validate_patient_photo_png(self):
        """PNG signature validated correctly."""
        body = b"\x89PNG\r\n\x1a\n" + b"x" * 100
        R2Storage.validate_patient_photo("image/png", body)  # Should not raise

    def test_validate_patient_photo_webp(self):
        """WebP signature validated correctly."""
        body = b"RIFF" + b"x" * 4 + b"WEBP" + b"x" * 100
        R2Storage.validate_patient_photo("image/webp", body)  # Should not raise

    def test_validate_patient_photo_invalid_signature(self):
        """Invalid signature raises InvalidUpload."""
        with self.assertRaises(InvalidUpload):
            R2Storage.validate_patient_photo("image/png", b"not a png")

    def test_validate_patient_photo_wrong_type(self):
        """Wrong content type for signature raises InvalidUpload."""
        with self.assertRaises(InvalidUpload):
            R2Storage.validate_patient_photo("image/jpeg", b"\x89PNG\r\n\x1a\n" + b"x" * 100)

    def test_validate_patient_photo_size_limit(self):
        """Size limit enforced."""
        large_body = b"\x89PNG\r\n\x1a\n" + b"x" * (6 * 1024 * 1024)
        with self.assertRaises(InvalidUpload):
            R2Storage.validate_patient_photo("image/png", large_body)


class TestImageResize(unittest.TestCase):
    """Tests for server-side image resize (R2 doesn't support on-the-fly transforms)."""

    def test_resize_large_image(self):
        """Large images are resized to max dimension."""
        # Create a large test image
        img = Image.new("RGB", (1024, 768), color="red")
        buf = io.BytesIO()
        img.save(buf, format="PNG")
        body = buf.getvalue()

        resized = _resize_image_if_needed(body, "image/png", max_dimension=512)
        resized_img = Image.open(io.BytesIO(resized))
        self.assertLessEqual(resized_img.width, 512)
        self.assertLessEqual(resized_img.height, 512)

    def test_no_resize_small_image(self):
        """Small images are not resized (but may be re-encoded)."""
        img = Image.new("RGB", (256, 256), color="blue")
        buf = io.BytesIO()
        img.save(buf, format="JPEG")
        body = buf.getvalue()

        resized = _resize_image_if_needed(body, "image/jpeg", max_dimension=512)
        # Image may be re-encoded but should be valid and same dimensions
        resized_img = Image.open(io.BytesIO(resized))
        self.assertEqual(resized_img.size, (256, 256))
        self.assertEqual(resized_img.mode, "RGB")


class TestFinalizeUploadVerification(unittest.TestCase):
    """Tests for object verification after copy in finalize_upload."""

    def setUp(self):
        self.mock_client = MagicMock()
        self.storage = R2Storage.__new__(R2Storage)
        self.storage.bucket = "test-bucket"
        self.storage.client = self.mock_client

    def test_finalize_verifies_copied_object(self):
        """finalize_upload verifies copied object via HEAD."""
        self.mock_client.head_object.return_value = {"ContentLength": 1024}

        final_key = self.storage.finalize_upload(
            storage_key=f"discharge-uploads/{TENANT_ID}/quarantine/{UPLOAD_ID}",
            tenant_id=TENANT_ID,
        )

        self.mock_client.head_object.assert_called_once()
        self.assertEqual(final_key, f"discharge-uploads/{TENANT_ID}/{UPLOAD_ID}")

    def test_finalize_fails_on_missing_content_length(self):
        """finalize_upload fails if copied object missing ContentLength."""
        self.mock_client.head_object.return_value = {}

        with self.assertRaises(StorageUnavailable):
            self.storage.finalize_upload(
                storage_key=f"discharge-uploads/{TENANT_ID}/quarantine/{UPLOAD_ID}",
                tenant_id=TENANT_ID,
            )

    def test_finalize_skips_non_quarantine_keys(self):
        """Already finalized keys are returned as-is."""
        final_key = f"discharge-uploads/{TENANT_ID}/{UPLOAD_ID}"
        result = self.storage.finalize_upload(
            storage_key=final_key,
            tenant_id=TENANT_ID,
        )
        self.assertEqual(result, final_key)
        self.mock_client.copy_object.assert_not_called()


class TestCrossTenantAccessPrevention(unittest.TestCase):
    """Tests for cross-tenant access prevention."""

    def setUp(self):
        self.mock_client = MagicMock()
        self.storage = R2Storage.__new__(R2Storage)
        self.storage.bucket = "test-bucket"
        self.storage.client = self.mock_client

    def test_read_rejects_other_tenant_key(self):
        """read_private_object rejects other tenant's key."""
        with self.assertRaises(StorageUnavailable):
            self.storage.read_private_object(
                storage_key=f"discharge-uploads/{OTHER_TENANT_ID}/final/{UPLOAD_ID}",
                content_type="application/pdf",
                tenant_id=TENANT_ID,
            )

    def test_delete_rejects_other_tenant_key(self):
        """delete rejects other tenant's key."""
        with self.assertRaises(StorageUnavailable):
            self.storage.delete(
                storage_key=f"discharge-uploads/{OTHER_TENANT_ID}/final/{UPLOAD_ID}",
                tenant_id=TENANT_ID,
            )

    def test_patient_photo_read_rejects_other_tenant(self):
        """read_private_object_photo rejects other tenant's key."""
        with self.assertRaises(StorageUnavailable):
            self.storage.read_private_object_photo(
                object_key=f"patient-photos/{OTHER_TENANT_ID}/{UPLOAD_ID}/hash",
                tenant_id=TENANT_ID,
            )

    def test_pdf_download_rejects_other_tenant(self):
        """create_pdf_download_url rejects other tenant's key."""
        with self.assertRaises(StorageUnavailable):
            self.storage.create_pdf_download_url(
                object_key=f"generated-pdfs/{OTHER_TENANT_ID}/{UPLOAD_ID}",
                tenant_id=TENANT_ID,
            )


class TestUploadValidationIntegration(unittest.TestCase):
    """Tests for verify_uploaded_object validation flow."""

    def setUp(self):
        self.mock_client = MagicMock()
        self.storage = R2Storage.__new__(R2Storage)
        self.storage.bucket = "test-bucket"
        self.storage.client = self.mock_client

    def test_verify_checks_size(self):
        """verify_uploaded_object checks ContentLength."""
        self.mock_client.head_object.return_value = {"ContentLength": 2048}
        with self.assertRaises(InvalidUpload):
            self.storage.verify_uploaded_object(
                storage_key=f"discharge-uploads/{TENANT_ID}/quarantine/{UPLOAD_ID}",
                expected_type="application/pdf",
                expected_size=1024,
                expected_checksum="a" * 44,
            )

    def test_verify_checks_content_type(self):
        """verify_uploaded_object checks ContentType."""
        self.mock_client.head_object.return_value = {
            "ContentLength": 1024,
            "ContentType": "image/png",
            "ChecksumSHA256": "a" * 44,
        }
        mock_get = MagicMock()
        mock_get.__enter__.return_value = mock_get
        mock_get["Body"].read.return_value = b"\xff\xd8\xff" + b"x" * 100
        self.mock_client.get_object.return_value = mock_get

        with self.assertRaises(InvalidUpload):
            self.storage.verify_uploaded_object(
                storage_key=f"discharge-uploads/{TENANT_ID}/quarantine/{UPLOAD_ID}",
                expected_type="application/pdf",
                expected_size=1024,
                expected_checksum="a" * 44,
            )

    def test_verify_checks_checksum(self):
        """verify_uploaded_object checks ChecksumSHA256."""
        self.mock_client.head_object.return_value = {
            "ContentLength": 1024,
            "ContentType": "application/pdf",
            "ChecksumSHA256": "b" * 44,
        }
        mock_get = MagicMock()
        mock_get.__enter__.return_value = mock_get
        mock_get["Body"].read.return_value = b"%PDF-1.4" + b"x" * 1000
        self.mock_client.get_object.return_value = mock_get

        with self.assertRaises(InvalidUpload):
            self.storage.verify_uploaded_object(
                storage_key=f"discharge-uploads/{TENANT_ID}/quarantine/{UPLOAD_ID}",
                expected_type="application/pdf",
                expected_size=1024,
                expected_checksum="a" * 44,
            )


if __name__ == "__main__":
    unittest.main()
