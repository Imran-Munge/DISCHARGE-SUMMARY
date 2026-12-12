"""Cloudflare R2 (S3-compatible) storage adapter for private patient documents and photos.

This module provides the unified storage interface for private file operations.
It uses boto3 with R2 endpoint configuration.

Key security features:
- Private bucket enforcement (R2 buckets are private by default)
- Tenant-scoped object keys (tenant_id embedded in key prefix)
- Short-lived presigned URLs (60s default, configurable)
- SSE-S3 encryption (AES-256 at rest, R2 default)
- Tenant verification on all read/delete operations
- No credentials in logs
"""

from __future__ import annotations

import base64
import hashlib
import io
import logging
import time
from dataclasses import dataclass
from urllib.parse import urlsplit
from uuid import UUID

import boto3
from botocore.config import Config
from botocore.exceptions import BotoCoreError, ClientError
from PIL import Image

from app.core.config import settings
from app.services.storage import InvalidUpload, StorageUnavailable
from app.services.upload_validation import ALLOWED_CONTENT_TYPES, validate_file_signature

logger = logging.getLogger(__name__)

PATIENT_PHOTO_TYPES = {"image/jpeg", "image/png", "image/webp"}
PATIENT_PHOTO_MAX_BYTES = 5 * 1024 * 1024
FORMAT_TO_CONTENT_TYPE = {"jpg": "image/jpeg", "jpeg": "image/jpeg", "png": "image/png", "webp": "image/webp"}
_R2_ENDPOINT_SUFFIX = ".r2.cloudflarestorage.com"

# Object key prefixes for tenant isolation
UPLOAD_PREFIX = "discharge-uploads"
PATIENT_PHOTO_PREFIX = "patient-photos"
PDF_PREFIX = "generated-pdfs"
WORD_PREFIX = "generated-words"
HOSPITAL_LOGO_PREFIX = "hospital-logos"


@dataclass(frozen=True)
class R2UploadGrant:
    """Grant for direct client-to-R2 upload via presigned URL."""
    storage_key: str
    url: str
    headers: dict[str, str]


def _resource_type(content_type: str) -> str:
    """Map content type to R2 storage classification."""
    return "audio" if content_type.startswith("audio/") else "document"


def _verify_tenant_in_key(tenant_id: UUID, object_key: str, expected_prefix: str) -> None:
    """Verify that object key belongs to the requesting tenant.

    This is a critical security check to prevent cross-tenant access
    even if an object key is guessed or leaked.
    """
    expected_start = f"{expected_prefix}/{tenant_id}/"
    if not object_key.startswith(expected_start):
        raise StorageUnavailable("Object key does not match tenant scope")


def _account_id_from_endpoint(endpoint_url: str) -> str | None:
    """Extract the account ID only from a canonical HTTPS R2 endpoint."""
    try:
        parsed = urlsplit(endpoint_url)
        port = parsed.port
    except ValueError:
        return None
    hostname = parsed.hostname or ""
    if (
        parsed.scheme != "https"
        or parsed.username is not None
        or parsed.password is not None
        or port is not None
        or parsed.path not in ("", "/")
        or parsed.query
        or parsed.fragment
        or not hostname.endswith(_R2_ENDPOINT_SUFFIX)
    ):
        return None
    account_id = hostname[:-len(_R2_ENDPOINT_SUFFIX)]
    return account_id if account_id and "." not in account_id else None


def _configured_account_id() -> str | None:
    configured_id = (settings.CLOUDFLARE_R2_ACCOUNT_ID or "").strip()
    endpoint = (settings.CLOUDFLARE_R2_ENDPOINT_URL or "").strip()
    endpoint_id = _account_id_from_endpoint(endpoint) if endpoint else None
    if configured_id:
        if endpoint and endpoint_id != configured_id:
            return None
        return configured_id
    return endpoint_id


def _resize_image_if_needed(body: bytes, content_type: str, max_dimension: int = 512, quality: int = 85) -> bytes:
    """Resize image to fit within max_dimension x max_dimension.

    Uses Pillow for server-side image transformation.
    """
    try:
        image = Image.open(io.BytesIO(body))
        # Convert to RGB if necessary (e.g., RGBA PNG)
        if image.mode in ("RGBA", "LA", "P"):
            # For WebP and PNG with transparency, keep as-is but ensure compatible mode
            if content_type == "image/webp" or content_type == "image/png":
                pass
            else:
                background = Image.new("RGB", image.size, (255, 255, 255))
                if image.mode == "P":
                    image = image.convert("RGBA")
                background.paste(image, mask=image.split()[-1] if image.mode in ("RGBA", "LA") else None)
                image = background
        elif image.mode != "RGB":
            image = image.convert("RGB")

        # Resize if larger than max dimension
        if max(image.width, image.height) > max_dimension:
            image.thumbnail((max_dimension, max_dimension), Image.Resampling.LANCZOS)

        output = io.BytesIO()
        if content_type == "image/png":
            image.save(output, format="PNG", optimize=True)
        elif content_type == "image/webp":
            image.save(output, format="WEBP", quality=quality, method=6)
        else:  # JPEG
            image.save(output, format="JPEG", quality=quality, optimize=True)
        return output.getvalue()
    except Exception as exc:
        raise StorageUnavailable("Failed to process patient photo") from exc


class R2Storage:
    """Unified R2 storage adapter for documents, audio, PDFs, and patient photos.

    All operations use tenant-scoped keys and short-lived presigned URLs.
    Handles private uploads, documents, audio, PDFs, and patient photos.
    """

    def __init__(self) -> None:
        """Initialize R2 client and validate bucket configuration.

        Raises:
            StorageUnavailable: If R2 is not configured.
        """
        # Check if R2 is configured
        account_id = _configured_account_id()
        if (
            not account_id
            or not settings.CLOUDFLARE_R2_ACCESS_KEY_ID
            or not settings.CLOUDFLARE_R2_SECRET_ACCESS_KEY
            or not settings.CLOUDFLARE_R2_BUCKET_NAME
        ):
            raise StorageUnavailable("R2 storage is not configured")

        self.bucket = settings.CLOUDFLARE_R2_BUCKET_NAME
        self.account_id = account_id

        # Configure boto3 client for R2
        endpoint_url = (settings.CLOUDFLARE_R2_ENDPOINT_URL or "").strip()
        if not endpoint_url:
            endpoint_url = f"https://{self.account_id}.r2.cloudflarestorage.com"

        region = settings.CLOUDFLARE_R2_REGION
        if region == "auto":
            region = "us-east-1"

        self.client = boto3.client(
            "s3",
            endpoint_url=endpoint_url,
            region_name=region,
            aws_access_key_id=settings.CLOUDFLARE_R2_ACCESS_KEY_ID,
            aws_secret_access_key=settings.CLOUDFLARE_R2_SECRET_ACCESS_KEY,
            config=Config(
                s3={"addressing_style": "virtual"},
                signature_version="s3v4",
                retries={"max_attempts": 3, "mode": "standard"},
            ),
        )

        # R2 buckets are private by default; no GetPublicAccessBlock API available
        # Runtime enforcement is via IAM policies and bucket configuration

    # =========================================================================
    # Document/Audio/PDF Storage (UploadObject)
    # =========================================================================

    def create_upload_grant(
        self,
        tenant_id: UUID,
        upload_id: UUID,
        content_type: str,
        size_bytes: int,
        checksum_sha256: str,
    ) -> R2UploadGrant:
        """Create a presigned PUT URL for direct client-to-R2 upload.

        The object is uploaded to a quarantine prefix and validated
        by the completion endpoint before being marked ready.
        """
        storage_key = f"{UPLOAD_PREFIX}/{tenant_id}/quarantine/{upload_id}"
        params = {
            "Bucket": self.bucket,
            "Key": storage_key,
            "ContentType": content_type,
            "ContentLength": size_bytes,
            "ChecksumSHA256": checksum_sha256,
        }

        try:
            url = self.client.generate_presigned_url(
                "put_object", Params=params, ExpiresIn=settings.UPLOAD_URL_TTL_SECONDS
            )
        except (BotoCoreError, ClientError) as exc:
            raise StorageUnavailable("Could not prepare private upload") from exc

        headers = {
            "Content-Type": content_type,
            "x-amz-checksum-sha256": checksum_sha256,
        }

        return R2UploadGrant(storage_key, url, headers)

    def verify_uploaded_object(
        self,
        storage_key: str,
        expected_type: str,
        expected_size: int,
        expected_checksum: str,
    ) -> None:
        """Verify an uploaded object matches expectations.

        Performs HEAD then GET to validate size, type, checksum, and file signature.
        """
        # Uploads are first stored under a tenant-scoped quarantine key and,
        # after successful validation, moved to the tenant-scoped final key:
        # discharge-uploads/{tenant_id}/quarantine/{upload_id}
        # discharge-uploads/{tenant_id}/{upload_id}
        if not storage_key.startswith(f"{UPLOAD_PREFIX}/"):
            raise StorageUnavailable("Invalid storage key prefix")
        parts = storage_key.split("/")
        valid_shape = (
            len(parts) == 3
            or (len(parts) == 4 and parts[2] == "quarantine")
        )
        if not valid_shape or not parts[1] or not parts[-1]:
            raise StorageUnavailable("Invalid storage key format")
        try:
            UUID(parts[1])
            UUID(parts[-1])
        except ValueError as exc:
            raise StorageUnavailable("Invalid storage key format") from exc
        # The API layer separately verifies the tenant ID against the request.

        try:
            result = self.client.head_object(
                Bucket=self.bucket, Key=storage_key, ChecksumMode="ENABLED"
            )
            if result.get("ContentLength") != expected_size:
                raise InvalidUpload("Uploaded size does not match the declared size")
            if result.get("ContentType") != expected_type:
                raise InvalidUpload("Uploaded content type does not match the declaration")
            if result.get("ChecksumSHA256") != expected_checksum:
                raise InvalidUpload("Uploaded checksum does not match the declaration")

            response = self.client.get_object(Bucket=self.bucket, Key=storage_key)
            try:
                body = response["Body"].read(settings.UPLOAD_MAX_BYTES + 1)
            finally:
                response["Body"].close()

            if len(body) > settings.UPLOAD_MAX_BYTES:
                raise InvalidUpload("Uploaded object exceeds the size limit")
            if base64.b64encode(hashlib.sha256(body).digest()).decode("ascii") != expected_checksum:
                raise InvalidUpload("Uploaded checksum verification failed")
            self._validate_file_signature(expected_type, body)
        except InvalidUpload:
            raise
        except (BotoCoreError, ClientError, KeyError) as exc:
            raise StorageUnavailable("Could not verify private upload") from exc

    @staticmethod
    def _validate_file_signature(content_type: str, body: bytes) -> None:
        validate_file_signature(content_type, body)

    def finalize_upload(self, storage_key: str, tenant_id: UUID) -> str:
        """Move uploaded object from quarantine to final location.

        Returns the final storage key (object key) for database storage.
        """
        _verify_tenant_in_key(tenant_id, storage_key, UPLOAD_PREFIX)
        if "/quarantine/" not in storage_key:
            # Already finalized or invalid
            return storage_key

        final_key = storage_key.replace("/quarantine/", "/", 1)
        try:
            # Copy to final location
            self.client.copy_object(
                Bucket=self.bucket,
                CopySource={"Bucket": self.bucket, "Key": storage_key},
                Key=final_key,
                MetadataDirective="COPY",
            )
            # Verify the copied object
            head = self.client.head_object(
                Bucket=self.bucket, Key=final_key, ChecksumMode="ENABLED"
            )
            if head.get("ContentLength") is None:
                raise StorageUnavailable("Finalized object verification failed: missing ContentLength")

            # Delete quarantine copy
            self.client.delete_object(Bucket=self.bucket, Key=storage_key)
        except (BotoCoreError, ClientError) as exc:
            raise StorageUnavailable("Could not finalize upload") from exc
        return final_key

    def read_private_object(self, storage_key: str, content_type: str, tenant_id: UUID) -> bytes:
        """Read a private object via presigned GET URL.

        Validates tenant ownership before generating URL.
        """
        _verify_tenant_in_key(tenant_id, storage_key, UPLOAD_PREFIX)

        try:
            url = self.client.generate_presigned_url(
                "get_object",
                Params={
                    "Bucket": self.bucket,
                    "Key": storage_key,
                    "ResponseContentDisposition": "attachment",
                    "ResponseContentType": content_type,
                },
                ExpiresIn=settings.UPLOAD_URL_TTL_SECONDS,
            )
        except (BotoCoreError, ClientError) as exc:
            raise StorageUnavailable("Could not prepare private download") from exc

        # Stream download with size limit
        import requests
        try:
            with requests.get(url, stream=True, timeout=(5, 30)) as response:
                response.raise_for_status()
                body = bytearray()
                for chunk in response.iter_content(chunk_size=64 * 1024):
                    if chunk:
                        body.extend(chunk)
                        if len(body) > settings.UPLOAD_MAX_BYTES:
                            raise InvalidUpload("Stored upload exceeds the size limit")
                result = bytes(body)
                if not result:
                    raise StorageUnavailable("R2 returned an empty object")
                return result
        except InvalidUpload:
            raise
        except (requests.RequestException, BotoCoreError, ClientError) as exc:
            raise StorageUnavailable("Could not retrieve private upload") from exc

    def delete(self, storage_key: str, tenant_id: UUID) -> None:
        """Delete a private object.

        Validates tenant ownership before deletion.
        """
        _verify_tenant_in_key(tenant_id, storage_key, UPLOAD_PREFIX)
        try:
            self.client.delete_object(Bucket=self.bucket, Key=storage_key)
        except (BotoCoreError, ClientError) as exc:
            raise StorageUnavailable("Could not delete private upload") from exc

    def create_download_url(self, storage_key: str, tenant_id: UUID, expires_in: int = 60) -> str:
        """Generate a presigned download URL for a private object.

        Validates tenant ownership before generating URL.
        """
        _verify_tenant_in_key(tenant_id, storage_key, UPLOAD_PREFIX)
        try:
            return self.client.generate_presigned_url(
                "get_object",
                Params={
                    "Bucket": self.bucket,
                    "Key": storage_key,
                    "ResponseContentDisposition": "attachment",
                    "ResponseContentType": "application/octet-stream",
                },
                ExpiresIn=expires_in,
            )
        except (BotoCoreError, ClientError) as exc:
            raise StorageUnavailable("Could not prepare private download") from exc

    # =========================================================================
    # Patient Photo Storage
    # =========================================================================

    @staticmethod
    def validate_patient_photo(content_type: str, body: bytes) -> None:
        """Validate patient photo content type, size, and signature."""
        if content_type not in PATIENT_PHOTO_TYPES:
            raise InvalidUpload("Use a JPEG, PNG, or WebP image")
        if not body or len(body) > PATIENT_PHOTO_MAX_BYTES:
            raise InvalidUpload("Photo must be between 1 byte and 5 MB")
        valid = (
            content_type == "image/jpeg" and body.startswith(b"\xff\xd8\xff")
        ) or (
            content_type == "image/png" and body.startswith(b"\x89PNG\r\n\x1a\n")
        ) or (
            content_type == "image/webp" and len(body) >= 12 and body[:4] == b"RIFF" and body[8:12] == b"WEBP"
        )
        if not valid:
            raise InvalidUpload("File content does not match the selected image type")

    def store_patient_photo(
        self,
        tenant_id: UUID,
        patient_id: UUID,
        content_type: str,
        body: bytes,
    ) -> str:
        """Store a patient photo with server-side resize to 512x512.

        Returns the R2 object key for database storage.
        """
        self.validate_patient_photo(content_type, body)

        # Resize image server-side (R2 doesn't support on-the-fly transforms)
        processed_body = _resize_image_if_needed(body, content_type)

        object_key = f"{PATIENT_PHOTO_PREFIX}/{tenant_id}/{patient_id}/{hashlib.sha256(processed_body).hexdigest()[:32]}"

        try:
            self.client.put_object(
                Bucket=self.bucket,
                Key=object_key,
                Body=processed_body,
                ContentType=content_type,
            )
        except (BotoCoreError, ClientError) as exc:
            raise StorageUnavailable("Could not store private patient photo") from exc

        return object_key

    def read_private_object_photo(self, object_key: str, tenant_id: UUID) -> tuple[bytes, str]:
        """Read a private patient photo via presigned GET URL.

        Returns (body, content_type).
        """
        _verify_tenant_in_key(tenant_id, object_key, PATIENT_PHOTO_PREFIX)

        try:
            # First get metadata to determine content type
            head = self.client.head_object(Bucket=self.bucket, Key=object_key)
            content_type = head.get("ContentType", "image/jpeg")

            url = self.client.generate_presigned_url(
                "get_object",
                Params={
                    "Bucket": self.bucket,
                    "Key": object_key,
                    "ResponseContentDisposition": "inline",
                    "ResponseContentType": content_type,
                },
                ExpiresIn=60,
            )
        except (BotoCoreError, ClientError) as exc:
            raise StorageUnavailable("Could not prepare private photo download") from exc

        import requests
        try:
            with requests.get(url, stream=True, timeout=(5, 20)) as response:
                response.raise_for_status()
                declared_length = response.headers.get("Content-Length")
                if declared_length and int(declared_length) > PATIENT_PHOTO_MAX_BYTES:
                    raise InvalidUpload("Stored photo exceeds the size limit")
                chunks = bytearray()
                for chunk in response.iter_content(chunk_size=64 * 1024):
                    if chunk:
                        chunks.extend(chunk)
                        if len(chunks) > PATIENT_PHOTO_MAX_BYTES:
                            raise InvalidUpload("Stored photo exceeds the size limit")
            body = bytes(chunks)
            self.validate_patient_photo(content_type, body)
            return body, content_type
        except InvalidUpload:
            raise
        except (requests.RequestException, BotoCoreError, ClientError) as exc:
            raise StorageUnavailable("Could not retrieve private patient photo") from exc

    def delete_private_object_photo(self, object_key: str, tenant_id: UUID) -> None:
        """Delete a private patient photo.

        Validates tenant ownership before deletion.
        """
        _verify_tenant_in_key(tenant_id, object_key, PATIENT_PHOTO_PREFIX)
        try:
            self.client.delete_object(Bucket=self.bucket, Key=object_key)
        except (BotoCoreError, ClientError) as exc:
            raise StorageUnavailable("Could not delete private patient photo") from exc

    # =========================================================================
    # PDF Storage (GeneratedPDF)
    # =========================================================================

    def store_pdf(
        self,
        tenant_id: UUID,
        encounter_id: UUID,
        pdf_bytes: bytes,
        draft_version_id: UUID | None = None,
    ) -> str:
        """Store a generated PDF.

        Returns the R2 object key for database storage.
        """
        version_suffix = f"/versions/{draft_version_id}" if draft_version_id else ""
        object_key = f"{PDF_PREFIX}/{tenant_id}/{encounter_id}{version_suffix}"
        try:
            self.client.put_object(
                Bucket=self.bucket,
                Key=object_key,
                Body=pdf_bytes,
                ContentType="application/pdf",
            )
        except (BotoCoreError, ClientError) as exc:
            raise StorageUnavailable("Could not store generated PDF") from exc
        return object_key

    def create_pdf_download_url(
        self,
        object_key: str,
        tenant_id: UUID,
        expires_in: int = 60,
        disposition: str = "attachment",
    ) -> str:
        """Generate a presigned URL for a generated PDF.

        Validates tenant ownership before generating URL.
        Uses 60s expiry (not 300s) for security consistency.
        """
        _verify_tenant_in_key(tenant_id, object_key, PDF_PREFIX)
        content_disposition = "inline" if disposition == "inline" else "attachment"
        try:
            return self.client.generate_presigned_url(
                "get_object",
                Params={
                    "Bucket": self.bucket,
                    "Key": object_key,
                    "ResponseContentDisposition": content_disposition,
                    "ResponseContentType": "application/pdf",
                },
                ExpiresIn=expires_in,
            )
        except (BotoCoreError, ClientError) as exc:
            raise StorageUnavailable("Could not prepare PDF download") from exc

    def read_pdf(self, object_key: str, tenant_id: UUID) -> bytes:
        """Read a private generated PDF after validating tenant ownership."""
        _verify_tenant_in_key(tenant_id, object_key, PDF_PREFIX)
        try:
            response = self.client.get_object(Bucket=self.bucket, Key=object_key)
            body = response["Body"]
            try:
                return body.read()
            finally:
                body.close()
        except (BotoCoreError, ClientError, KeyError, OSError) as exc:
            raise StorageUnavailable("Could not read generated PDF") from exc

    def delete_pdf(self, object_key: str, tenant_id: UUID) -> None:
        """Delete a private generated PDF after validating tenant ownership."""
        _verify_tenant_in_key(tenant_id, object_key, PDF_PREFIX)
        try:
            self.client.delete_object(Bucket=self.bucket, Key=object_key)
        except (BotoCoreError, ClientError) as exc:
            raise StorageUnavailable("Could not delete generated PDF") from exc

    # =========================================================================
    # Word Storage (GeneratedWord)
    # =========================================================================

    def store_word(
        self,
        tenant_id: UUID,
        encounter_id: UUID,
        word_bytes: bytes,
        draft_version_id: UUID | None = None,
    ) -> str:
        """Store a generated Word document.

        Returns the R2 object key for database storage.
        """
        version_suffix = f"/versions/{draft_version_id}" if draft_version_id else ""
        object_key = f"{WORD_PREFIX}/{tenant_id}/{encounter_id}{version_suffix}"
        try:
            self.client.put_object(
                Bucket=self.bucket,
                Key=object_key,
                Body=word_bytes,
                ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
            )
        except (BotoCoreError, ClientError) as exc:
            raise StorageUnavailable("Could not store generated Word document") from exc
        return object_key

    def create_word_download_url(self, object_key: str, tenant_id: UUID, expires_in: int = 60) -> str:
        """Generate a presigned download URL for a generated Word document.

        Validates tenant ownership before generating URL.
        Uses 60s expiry for security consistency.
        """
        _verify_tenant_in_key(tenant_id, object_key, WORD_PREFIX)
        try:
            return self.client.generate_presigned_url(
                "get_object",
                Params={
                    "Bucket": self.bucket,
                    "Key": object_key,
                    "ResponseContentDisposition": "attachment",
                    "ResponseContentType": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
                },
                ExpiresIn=expires_in,
            )
        except (BotoCoreError, ClientError) as exc:
            raise StorageUnavailable("Could not prepare Word download") from exc

    def delete_word(self, object_key: str, tenant_id: UUID) -> None:
        """Delete a private generated Word document after tenant validation."""
        _verify_tenant_in_key(tenant_id, object_key, WORD_PREFIX)
        try:
            self.client.delete_object(Bucket=self.bucket, Key=object_key)
        except (BotoCoreError, ClientError) as exc:
            raise StorageUnavailable("Could not delete generated Word document") from exc

    # =========================================================================
    # Hospital Logo Storage
    # =========================================================================

    def store_hospital_logo(
        self,
        tenant_id: UUID,
        content_type: str,
        body: bytes,
    ) -> str:
        """Store a hospital logo.

        Returns the R2 object key for database storage.
        """
        if content_type not in PATIENT_PHOTO_TYPES:
            raise InvalidUpload("Logo must be JPEG, PNG, or WebP")
        if not body or len(body) > PATIENT_PHOTO_MAX_BYTES:
            raise InvalidUpload("Logo must be between 1 byte and 5 MB")

        object_key = f"{HOSPITAL_LOGO_PREFIX}/{tenant_id}/logo"
        try:
            self.client.put_object(
                Bucket=self.bucket,
                Key=object_key,
                Body=body,
                ContentType=content_type,
            )
        except (BotoCoreError, ClientError) as exc:
            raise StorageUnavailable("Could not store hospital logo") from exc
        return object_key

    def create_hospital_logo_url(self, object_key: str, tenant_id: UUID, expires_in: int = 3600) -> str:
        """Generate a presigned URL for a hospital logo (longer expiry for branding)."""
        _verify_tenant_in_key(tenant_id, object_key, HOSPITAL_LOGO_PREFIX)
        try:
            head = self.client.head_object(Bucket=self.bucket, Key=object_key)
            content_type = head.get("ContentType", "image/png")
            return self.client.generate_presigned_url(
                "get_object",
                Params={
                    "Bucket": self.bucket,
                    "Key": object_key,
                    "ResponseContentDisposition": "inline",
                    "ResponseContentType": content_type,
                },
                ExpiresIn=expires_in,
            )
        except (BotoCoreError, ClientError) as exc:
            raise StorageUnavailable("Could not prepare logo download") from exc

    def delete_hospital_logo(self, object_key: str, tenant_id: UUID) -> None:
        """Delete a hospital logo."""
        _verify_tenant_in_key(tenant_id, object_key, HOSPITAL_LOGO_PREFIX)
        try:
            self.client.delete_object(Bucket=self.bucket, Key=object_key)
        except (BotoCoreError, ClientError) as exc:
            raise StorageUnavailable("Could not delete hospital logo") from exc


# =========================================================================
# Factory Function
# =========================================================================

def get_storage() -> R2Storage:
    """Get the configured storage backend.

    Returns R2Storage if R2 is configured, otherwise raises StorageUnavailable.
    """
    return R2Storage()


def is_r2_configured() -> bool:
    """Check if R2 storage is configured and available.

    Ignores placeholder/test values that might be in .env.example or test configs.
    """
    account_id = _configured_account_id()
    access_key = (settings.CLOUDFLARE_R2_ACCESS_KEY_ID or "").strip()
    secret_key = (settings.CLOUDFLARE_R2_SECRET_ACCESS_KEY or "").strip()
    bucket_name = (settings.CLOUDFLARE_R2_BUCKET_NAME or "").strip()

    # Check for placeholder values
    placeholder_indicators = ("your_", "placeholder", "test-", "example", "dummy", "fake")
    for val in (account_id, access_key, secret_key, bucket_name):
        if not val:
            return False
        if any(indicator in val.lower() for indicator in placeholder_indicators):
            return False

    return True
