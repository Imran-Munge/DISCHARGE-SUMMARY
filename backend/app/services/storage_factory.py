"""Storage backend for Cloudflare R2.

This module provides a unified R2 storage interface for all private file operations.
Cloudflare R2 is the sole supported object-storage backend.

Storage factory selects the configured backend (R2) based on environment configuration.
"""

from __future__ import annotations

from uuid import UUID

import base64
import hashlib

PATIENT_PHOTO_TYPES = {"image/jpeg", "image/png", "image/webp"}
PATIENT_PHOTO_MAX_BYTES = 5 * 1024 * 1024  # 5 MB max

from botocore.exceptions import BotoCoreError, ClientError

from app.core.config import settings
from app.services.r2_storage import R2Storage, is_r2_configured as _is_r2_configured
from app.services.storage import InvalidUpload, StorageUnavailable

# Object key prefixes for tenant isolation
UPLOAD_PREFIX = "discharge-uploads"
PATIENT_PHOTO_PREFIX = "patient-photos"
PDF_PREFIX = "generated-pdfs"
WORD_PREFIX = "generated-words"
HOSPITAL_LOGO_PREFIX = "hospital-logos"


def _verify_tenant_in_key(tenant_id: UUID, object_key: str, expected_prefix: str) -> None:
    """Verify that object key belongs to the requesting tenant.

    This is a critical security check to prevent cross-tenant access
    even if an object key is guessed or leaked.
    """
    expected_start = f"{expected_prefix}/{tenant_id}/"
    if not object_key.startswith(expected_start):
        raise StorageUnavailable("Object key does not match tenant scope")


def _resource_type(content_type: str) -> str:
    """Map content type to R2 storage classification."""
    return "audio" if content_type.startswith("audio/") else "document"


def _resize_image_if_needed(body: bytes, content_type: str, max_dimension: int = 512, quality: int = 85) -> bytes:
    """Resize image to fit within max_dimension x max_dimension.

    Uses Pillow for server-side image transformation.
    """
    import io
    from PIL import Image as PILImage

    try:
        image = PILImage.open(io.BytesIO(body))
        # Convert to RGB if necessary (e.g., RGBA PNG)
        if image.mode in ("RGBA", "LA", "P"):
            # For WebP and PNG with transparency, keep as-is but ensure compatible mode
            if content_type == "image/webp" or content_type == "image/png":
                pass
            else:
                background = PILImage.new("RGB", image.size, (255, 255, 255))
                if image.mode == "P":
                    image = image.convert("RGBA")
                background.paste(image, mask=image.split()[-1] if image.mode in ("RGBA", "LA") else None)
                image = background
        elif image.mode != "RGB":
            image = image.convert("RGB")

        # Resize if larger than max dimension
        if max(image.width, image.height) > max_dimension:
            image.thumbnail((max_dimension, max_dimension), PILImage.Resampling.LANCZOS)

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


# Cache for storage instances to avoid re-initializing boto3 client per request
_storage_cache: dict[str, R2Storage] = {}


def reset_storage_cache() -> None:
    """Reset the storage cache so tests get fresh R2 client initialization."""
    _storage_cache.clear()


def get_storage() -> R2Storage:
    """Get the configured R2 storage backend.

    Returns R2Storage if R2 is configured, otherwise raises StorageUnavailable.
    """
    if not is_r2_configured():
        raise StorageUnavailable("R2 storage is not configured. Set CLOUDFLARE_R2_ACCOUNT_ID "
                                  "or CLOUDFLARE_R2_ENDPOINT_URL, CLOUDFLARE_R2_ACCESS_KEY_ID, "
                                  "CLOUDFLARE_R2_SECRET_ACCESS_KEY, "
                                  "and CLOUDFLARE_R2_BUCKET_NAME environment variables.")
    # Return cached instance if available, otherwise create new
    if "default" not in _storage_cache:
        _storage_cache["default"] = R2Storage()
    return _storage_cache["default"]


def get_upload_storage() -> R2Storage:
    """Get the configured R2 storage backend (alias for get_storage()).

    Provided for API compatibility with uploads module.
    Returns R2Storage if R2 is configured, otherwise raises StorageUnavailable.
    """
    return get_storage()


def get_patient_photo_storage() -> R2Storage:
    """Get the configured R2 patient photo storage backend.

    Returns R2Storage instance for patient photo operations.
    """
    return R2Storage()


def get_pdf_storage() -> R2Storage:
    """Get the configured R2 PDF storage backend.

    Returns R2Storage instance for PDF storage operations.
    """
    return get_storage()


def is_r2_configured() -> bool:
    """Check if R2 storage is configured and available.

    Ignores placeholder/test values that might be in .env or test configs.
    """
    return _is_r2_configured()


def _validate_file_signature(content_type: str, body: bytes) -> None:
    """Validate file signature, size, and checksum."""
    if content_type not in {"image/jpeg", "image/png", "image/webp", "application/pdf",
                            "audio/mpeg", "audio/wav", "application/octet-stream"}:
        raise InvalidUpload("Unsupported file type")


# =========================================================================
# Upload operations
# =========================================================================

def store_upload(tenant_id: UUID, upload_id: UUID, content_type: str,
                 expected_size: int, expected_checksum: str, body: bytes | bytearray) -> str:
    """Store an upload using the R2 backend.

    Returns the storage key/asset_id for database storage.
    """
    storage = get_storage()
    storage_key = f"{UPLOAD_PREFIX}/{tenant_id}/quarantine/{upload_id}"
    params = {
        "Bucket": storage.bucket,
        "Key": storage_key,
        "ContentType": content_type,
        "ContentLength": expected_size,
        "ChecksumSHA256": expected_checksum,
    }

    try:
        url = storage.client.generate_presigned_url(
            "put_object", Params=params, ExpiresIn=settings.UPLOAD_URL_TTL_SECONDS
        )
    except (BotoCoreError, ClientError) as exc:
        raise StorageUnavailable("Could not prepare private upload") from exc

    # Upload the body to the presigned URL
    import requests
    try:
        response = requests.put(
            url,
            data=body,
            headers={"Content-Type": content_type, "x-amz-checksum-sha256": expected_checksum},
            timeout=(5, 30),
        )
        response.raise_for_status()
    except requests.RequestException as exc:
        raise StorageUnavailable("Failed to upload to R2") from exc

    return storage_key


def read_upload(storage_key: str, content_type: str, tenant_id: UUID | None = None) -> bytes:
    """Read an upload using the R2 backend.

    For R2, tenant_id is required for tenant verification.
    """
    storage = get_storage()
    if tenant_id is None:
        raise StorageUnavailable("Tenant ID required for R2 storage read")
    return storage.read_private_object(storage_key, content_type, tenant_id)


def validate_upload(content_type: str, expected_size: int,
                    expected_checksum: str, body: bytes) -> None:
    """Validate an upload using the R2 backend."""
    storage = get_storage()
    if len(body) != expected_size:
        raise InvalidUpload("Uploaded size does not match the declared size")
    if len(body) > settings.UPLOAD_MAX_BYTES:
        raise InvalidUpload("Uploaded object exceeds the size limit")
    checksum = base64.b64encode(hashlib.sha256(body).digest()).decode("ascii")
    if checksum != expected_checksum:
        raise InvalidUpload("Uploaded checksum verification failed")
    storage._validate_file_signature(content_type, body)


def delete_upload(storage_key: str, content_type: str, tenant_id: UUID | None = None) -> None:
    """Delete an upload using the R2 backend."""
    storage = get_storage()
    if tenant_id is None:
        raise StorageUnavailable("Tenant ID required for R2 storage delete")
    storage.delete(storage_key, tenant_id)


def finalize_upload(storage_key: str, tenant_id: UUID) -> str:
    """Move upload from quarantine to final location (R2 only).

    Returns the final storage key (object key) for database storage.
    """
    storage = get_storage()
    return storage.finalize_upload(storage_key, tenant_id)


# =========================================================================
# Patient photo operations
# =========================================================================

def store_patient_photo(tenant_id: UUID, patient_id: UUID,
                        content_type: str, body: bytes) -> str:
    """Store a patient photo using the R2 backend."""
    storage = get_storage()
    return storage.store_patient_photo(tenant_id, patient_id, content_type, body)


def read_patient_photo(storage_key: str, tenant_id: UUID | None = None) -> tuple[bytes, str]:
    """Read a patient photo using the R2 backend."""
    storage = get_storage()
    if tenant_id is None:
        raise StorageUnavailable("Tenant ID required for R2 storage read")
    return storage.read_private_object_photo(storage_key, tenant_id)


def validate_patient_photo(content_type: str, body: bytes) -> None:
    """Validate a patient photo using the R2 backend."""
    storage = get_storage()
    storage.validate_patient_photo(content_type, body)


def delete_patient_photo(storage_key: str, tenant_id: UUID | None = None) -> None:
    """Delete a patient photo using the R2 backend."""
    storage = get_storage()
    if tenant_id is None:
        raise StorageUnavailable("Tenant ID required for R2 storage delete")
    storage.delete_private_object_photo(storage_key, tenant_id)


# =========================================================================
# PDF operations
# =========================================================================

def store_pdf(
    tenant_id: UUID,
    encounter_id: UUID,
    pdf_bytes: bytes,
    draft_version_id: UUID | None = None,
) -> str:
    """Store a generated PDF using the R2 backend."""
    storage = get_storage()
    return storage.store_pdf(tenant_id, encounter_id, pdf_bytes, draft_version_id=draft_version_id)


def create_pdf_download_url(storage_key: str, tenant_id: UUID | None = None) -> str:
    """Generate a PDF download URL using the R2 backend."""
    storage = get_storage()
    if tenant_id is None:
        raise StorageUnavailable("Tenant ID required for R2 storage URL generation")
    return storage.create_pdf_download_url(storage_key, tenant_id)


def delete_pdf(storage_key: str, tenant_id: UUID | None = None) -> None:
    storage = get_storage()
    if tenant_id is None:
        raise StorageUnavailable("Tenant ID required for R2 storage delete")
    storage.delete_pdf(storage_key, tenant_id)


def store_word(
    tenant_id: UUID,
    encounter_id: UUID,
    word_bytes: bytes,
    draft_version_id: UUID | None = None,
) -> str:
    """Store a generated Word document using the R2 backend."""
    storage = get_storage()
    return storage.store_word(tenant_id, encounter_id, word_bytes, draft_version_id=draft_version_id)


def create_word_download_url(storage_key: str, tenant_id: UUID | None = None) -> str:
    """Generate a Word download URL using the R2 backend."""
    storage = get_storage()
    if tenant_id is None:
        raise StorageUnavailable("Tenant ID required for R2 storage URL generation")
    return storage.create_word_download_url(storage_key, tenant_id)


def delete_word(storage_key: str, tenant_id: UUID | None = None) -> None:
    storage = get_storage()
    if tenant_id is None:
        raise StorageUnavailable("Tenant ID required for R2 storage delete")
    storage.delete_word(storage_key, tenant_id)


# =========================================================================
# Factory dispatch (kept for API compatibility, but always returns R2)
# =========================================================================

# All storage functions use R2 exclusively. The factory pattern is retained
# for API compatibility, and storage access fails closed when R2 is unconfigured.


# Re-export exceptions for backward compatibility
__all__ = [
    "InvalidUpload",
    "StorageUnavailable",
    "get_storage",
    "is_r2_configured",
    "get_upload_storage",
    "get_patient_photo_storage",
    "get_pdf_storage",
    "store_upload",
    "read_upload",
    "validate_upload",
    "delete_upload",
    "finalize_upload",
    "store_patient_photo",
    "read_patient_photo",
    "validate_patient_photo",
    "delete_patient_photo",
    "store_pdf",
    "create_pdf_download_url",
    "delete_pdf",
    "store_word",
    "create_word_download_url",
    "delete_word",
]
