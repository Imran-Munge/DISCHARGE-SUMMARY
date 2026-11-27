"""Storage backend factory for selecting between R2 and Cloudinary adapters.

This module provides a unified interface for storage operations that
automatically selects the configured backend (R2 or Cloudinary) based
on environment configuration.
"""

from __future__ import annotations

from uuid import UUID

from app.core.config import settings
from app.services.storage import InvalidUpload, StorageUnavailable
from app.services.r2_storage import R2Storage, is_r2_configured

# Import Cloudinary classes at module level to avoid NameError in static methods
try:
    from app.services.cloudinary_upload_storage import CloudinaryUploadStorage
except ImportError:
    CloudinaryUploadStorage = None

try:
    from app.services.patient_photo_storage import CloudinaryPatientPhotoStorage
except ImportError:
    CloudinaryPatientPhotoStorage = None


# Re-export exceptions for backward compatibility
__all__ = [
    "InvalidUpload",
    "StorageUnavailable",
    "get_storage",
    "is_r2_configured",
    "get_upload_storage",
    "get_patient_photo_storage",
    "get_pdf_storage",
]


class _CloudinaryUploadStorageProxy:
    """Proxy that delegates to CloudinaryUploadStorage for backward compatibility."""

    def __init__(self):
        if CloudinaryUploadStorage is None:
            raise StorageUnavailable("Cloudinary storage not available")
        self._storage = CloudinaryUploadStorage()

    def store(self, tenant_id: UUID, upload_id: UUID, content_type: str,
              expected_size: int, expected_checksum: str, body: bytes) -> str:
        return self._storage.store(tenant_id, upload_id, content_type,
                                   expected_size, expected_checksum, body)

    def read_private_object(self, asset_id: str, content_type: str) -> bytes:
        return self._storage.read_private_object(asset_id, content_type)

    def delete(self, asset_id: str, content_type: str) -> None:
        return self._storage.delete(asset_id, content_type)

    @staticmethod
    def validate(content_type: str, expected_size: int, expected_checksum: str, body: bytes) -> None:
        if CloudinaryUploadStorage is None:
            raise StorageUnavailable("Cloudinary storage not available")
        return CloudinaryUploadStorage.validate(content_type, expected_size, expected_checksum, body)


class _CloudinaryPatientPhotoStorageProxy:
    """Proxy that delegates to CloudinaryPatientPhotoStorage for backward compatibility."""

    def __init__(self):
        if CloudinaryPatientPhotoStorage is None:
            raise StorageUnavailable("Cloudinary patient photo storage not available")
        self._storage = CloudinaryPatientPhotoStorage()

    def store_patient_photo(self, tenant_id: UUID, patient_id: UUID,
                            content_type: str, body: bytes) -> str:
        return self._storage.store_patient_photo(tenant_id, patient_id, content_type, body)

    def read_private_object(self, asset_id: str) -> tuple[bytes, str]:
        return self._storage.read_private_object(asset_id)

    def delete_private_object(self, asset_id: str) -> None:
        return self._storage.delete_private_object(asset_id)

    @staticmethod
    def validate_patient_photo(content_type: str, body: bytes) -> None:
        if CloudinaryPatientPhotoStorage is None:
            raise StorageUnavailable("Cloudinary patient photo storage not available")
        return CloudinaryPatientPhotoStorage.validate_patient_photo(content_type, body)


class _CloudinaryPDFStorageProxy:
    """Proxy for PDF download URL generation via Cloudinary."""

    def create_pdf_download_url(self, storage_key: str, tenant_id: UUID) -> str:
        from app.services.pdf import get_pdf_download_url
        return get_pdf_download_url(storage_key, tenant_id)


# Global instances (lazy initialization)
_r2_storage: R2Storage | None = None
_cloudinary_upload_storage: _CloudinaryUploadStorageProxy | None = None
_cloudinary_photo_storage: _CloudinaryPatientPhotoStorageProxy | None = None
_cloudinary_pdf_storage: _CloudinaryPDFStorageProxy | None = None


def get_storage() -> R2Storage | _CloudinaryUploadStorageProxy:
    """Get the configured storage backend for document/audio uploads.

    Returns R2Storage if R2 is configured, otherwise CloudinaryUploadStorage.
    """
    global _r2_storage, _cloudinary_upload_storage

    if is_r2_configured():
        if _r2_storage is None:
            _r2_storage = R2Storage()
        return _r2_storage
    else:
        if _cloudinary_upload_storage is None:
            _cloudinary_upload_storage = _CloudinaryUploadStorageProxy()
        return _cloudinary_upload_storage


def get_patient_photo_storage() -> R2Storage | _CloudinaryPatientPhotoStorageProxy:
    """Get the configured storage backend for patient photos.

    Returns R2Storage if R2 is configured, otherwise CloudinaryPatientPhotoStorage.
    """
    global _r2_storage, _cloudinary_photo_storage

    if is_r2_configured():
        if _r2_storage is None:
            _r2_storage = R2Storage()
        return _r2_storage
    else:
        if _cloudinary_photo_storage is None:
            _cloudinary_photo_storage = _CloudinaryPatientPhotoStorageProxy()
        return _cloudinary_photo_storage


def get_pdf_storage() -> R2Storage | _CloudinaryPDFStorageProxy:
    """Get the configured storage backend for PDF operations.

    Returns R2Storage if R2 is configured, otherwise Cloudinary PDF utilities.
    """
    global _r2_storage, _cloudinary_pdf_storage

    if is_r2_configured():
        if _r2_storage is None:
            _r2_storage = R2Storage()
        return _r2_storage
    else:
        if _cloudinary_pdf_storage is None:
            _cloudinary_pdf_storage = _CloudinaryPDFStorageProxy()
        return _cloudinary_pdf_storage


def get_upload_storage() -> R2Storage | _CloudinaryUploadStorageProxy:
    """Alias for get_storage() for clarity in upload endpoints."""
    return get_storage()


# Compatibility functions that work with both backends
# These provide a unified interface regardless of backend


def store_upload(tenant_id: UUID, upload_id: UUID, content_type: str,
                 expected_size: int, expected_checksum: str, body: bytes) -> str:
    """Store an upload using the configured backend.

    Returns the storage key/asset_id for database storage.
    """
    storage = get_upload_storage()
    if isinstance(storage, R2Storage):
        # R2: create presigned URL grant, then upload body to it
        grant = storage.create_upload_grant(tenant_id, upload_id, content_type,
                                            expected_size, expected_checksum)
        # Upload the body to the presigned URL
        import requests
        try:
            response = requests.put(
                grant.url,
                data=body,
                headers=grant.headers,
                timeout=(5, 30),
            )
            response.raise_for_status()
        except requests.RequestException as exc:
            raise StorageUnavailable("Failed to upload to R2") from exc
        # Return the quarantine key (completion will finalize it)
        return grant.storage_key
    else:
        return storage.store(tenant_id, upload_id, content_type,
                             expected_size, expected_checksum, body)


def read_upload(storage_key: str, content_type: str, tenant_id: UUID | None = None) -> bytes:
    """Read an upload using the configured backend.

    For R2, tenant_id is required for tenant verification.
    For Cloudinary, tenant_id is not used (asset_id is immutable).
    """
    storage = get_upload_storage()
    if isinstance(storage, R2Storage):
        if tenant_id is None:
            raise StorageUnavailable("Tenant ID required for R2 storage read")
        return storage.read_private_object(storage_key, content_type, tenant_id)
    else:
        return storage.read_private_object(storage_key, content_type)


def validate_upload(content_type: str, expected_size: int,
                    expected_checksum: str, body: bytes) -> None:
    """Validate an upload using the configured backend."""
    storage = get_upload_storage()
    if isinstance(storage, R2Storage):
        storage._validate_file_signature(content_type, body)
        # R2 validation is done in verify_uploaded_object
        if len(body) != expected_size:
            raise InvalidUpload("Uploaded size does not match the declared size")
        if len(body) > settings.UPLOAD_MAX_BYTES:
            raise InvalidUpload("Uploaded object exceeds the size limit")
        checksum = base64.b64encode(hashlib.sha256(body).digest()).decode("ascii")
        if checksum != expected_checksum:
            raise InvalidUpload("Uploaded checksum verification failed")
    else:
        storage.validate(content_type, expected_size, expected_checksum, body)


def delete_upload(storage_key: str, content_type: str, tenant_id: UUID | None = None) -> None:
    """Delete an upload using the configured backend."""
    storage = get_upload_storage()
    if isinstance(storage, R2Storage):
        if tenant_id is None:
            raise StorageUnavailable("Tenant ID required for R2 storage delete")
        storage.delete(storage_key, tenant_id)
    else:
        storage.delete(storage_key, content_type)


def finalize_upload(storage_key: str, tenant_id: UUID) -> str:
    """Move upload from quarantine to final location (R2 only).

    For Cloudinary, this is a no-op as uploads go directly to final location.
    """
    storage = get_upload_storage()
    if isinstance(storage, R2Storage):
        return storage.finalize_upload(storage_key, tenant_id)
    else:
        return storage_key


def store_patient_photo(tenant_id: UUID, patient_id: UUID,
                        content_type: str, body: bytes) -> str:
    """Store a patient photo using the configured backend."""
    storage = get_patient_photo_storage()
    if isinstance(storage, R2Storage):
        return storage.store_patient_photo(tenant_id, patient_id, content_type, body)
    else:
        return storage.store_patient_photo(tenant_id, patient_id, content_type, body)


def read_patient_photo(storage_key: str, tenant_id: UUID | None = None) -> tuple[bytes, str]:
    """Read a patient photo using the configured backend."""
    storage = get_patient_photo_storage()
    if isinstance(storage, R2Storage):
        if tenant_id is None:
            raise StorageUnavailable("Tenant ID required for R2 storage read")
        return storage.read_private_object_photo(storage_key, tenant_id)
    else:
        return storage.read_private_object(storage_key)


def validate_patient_photo(content_type: str, body: bytes) -> None:
    """Validate a patient photo using the configured backend."""
    storage = get_patient_photo_storage()
    if isinstance(storage, R2Storage):
        storage.validate_patient_photo(content_type, body)
    else:
        # For Cloudinary, validation is a staticmethod on the class
        from app.services.patient_photo_storage import CloudinaryPatientPhotoStorage
        CloudinaryPatientPhotoStorage.validate_patient_photo(content_type, body)


def delete_patient_photo(storage_key: str, tenant_id: UUID | None = None) -> None:
    """Delete a patient photo using the configured backend."""
    storage = get_patient_photo_storage()
    if isinstance(storage, R2Storage):
        if tenant_id is None:
            raise StorageUnavailable("Tenant ID required for R2 storage delete")
        storage.delete_private_object_photo(storage_key, tenant_id)
    else:
        storage.delete_private_object(storage_key)


def store_pdf(tenant_id: UUID, encounter_id: UUID, pdf_bytes: bytes) -> str:
    """Store a generated PDF using the configured backend."""
    storage = get_pdf_storage()
    if isinstance(storage, R2Storage):
        return storage.store_pdf(tenant_id, encounter_id, pdf_bytes)
    else:
        # Cloudinary uses CloudinaryUploadStorage
        from app.services.cloudinary_upload_storage import CloudinaryUploadStorage
        storage = CloudinaryUploadStorage()
        return storage.store(tenant_id, encounter_id, "application/pdf",
                             len(pdf_bytes), "", pdf_bytes)


def create_pdf_download_url(storage_key: str, tenant_id: UUID | None = None) -> str:
    """Generate a PDF download URL using the configured backend."""
    storage = get_pdf_storage()
    if isinstance(storage, R2Storage):
        if tenant_id is None:
            raise StorageUnavailable("Tenant ID required for R2 storage URL generation")
        return storage.create_pdf_download_url(storage_key, tenant_id)
    else:
        if tenant_id is None:
            raise StorageUnavailable("Tenant ID required for Cloudinary storage URL generation")
        return storage.create_pdf_download_url(storage_key, tenant_id)


def reset_storage_cache() -> None:
    """Reset all cached storage instances.

    Must be called after monkeypatching settings to ensure each test
    gets a fresh initialization respecting the overridden values.
    This is invoked from conftest.py _isolated_test_settings.
    """
    global _r2_storage, _cloudinary_upload_storage, _cloudinary_photo_storage, _cloudinary_pdf_storage
    _r2_storage = None
    _cloudinary_upload_storage = None
    _cloudinary_photo_storage = None
    _cloudinary_pdf_storage = None


# Import for validation functions
import base64
import hashlib