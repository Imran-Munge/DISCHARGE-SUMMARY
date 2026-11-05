from __future__ import annotations

import base64
import hashlib
import io
import time
from uuid import UUID

import cloudinary
import cloudinary.api
import cloudinary.uploader
import cloudinary.utils
import requests

from app.core.config import settings
from app.services.upload_validation import ALLOWED_CONTENT_TYPES, InvalidUpload, StorageUnavailable, validate_file_signature


def _resource_type(content_type: str) -> str:
    return "video" if content_type.startswith("audio/") else "raw"


class CloudinaryUploadStorage:
    """Authenticated Cloudinary storage for scanned discharge documents and audio."""

    def __init__(self) -> None:
        if not all((settings.CLOUDINARY_CLOUD_NAME, settings.CLOUDINARY_API_KEY, settings.CLOUDINARY_API_SECRET)):
            raise StorageUnavailable("Private upload storage is not configured")
        cloudinary.config(
            cloud_name=settings.CLOUDINARY_CLOUD_NAME,
            api_key=settings.CLOUDINARY_API_KEY,
            api_secret=settings.CLOUDINARY_API_SECRET,
            secure=True,
        )

    def store(self, tenant_id: UUID, upload_id: UUID, content_type: str, expected_size: int,
              expected_checksum: str, body: bytes) -> str:
        self.validate(content_type, expected_size, expected_checksum, body)
        public_id = f"discharge-uploads/{tenant_id}/{upload_id}"
        try:
            result = cloudinary.uploader.upload(
                io.BytesIO(body), resource_type=_resource_type(content_type), type="authenticated",
                public_id=public_id, overwrite=True, unique_filename=False,
                context={"upload_id": str(upload_id), "tenant_id": str(tenant_id)}, timeout=30,
            )
        except (cloudinary.exceptions.Error, requests.RequestException) as exc:
            raise StorageUnavailable("Could not store private upload") from exc
        asset_id = result.get("asset_id") if isinstance(result, dict) else None
        if not asset_id or result.get("type") != "authenticated" or result.get("resource_type") != _resource_type(content_type):
            raise StorageUnavailable("Cloudinary did not confirm an authenticated upload")
        return asset_id

    @staticmethod
    def validate(content_type: str, expected_size: int, expected_checksum: str, body: bytes) -> None:
        if content_type not in ALLOWED_CONTENT_TYPES:
            raise InvalidUpload("Unsupported file type")
        if not body or len(body) != expected_size:
            raise InvalidUpload("Uploaded size does not match the declared size")
        if len(body) > settings.UPLOAD_MAX_BYTES:
            raise InvalidUpload("Uploaded object exceeds the size limit")
        checksum = base64.b64encode(hashlib.sha256(body).digest()).decode("ascii")
        if checksum != expected_checksum:
            raise InvalidUpload("Uploaded checksum verification failed")
        validate_file_signature(content_type, body)

    def read_private_object(self, asset_id: str, content_type: str) -> bytes:
        resource_type = _resource_type(content_type)
        try:
            asset = cloudinary.api.resource_by_asset_id(asset_id, resource_type=resource_type)
            if (not isinstance(asset, dict) or asset.get("asset_id") != asset_id
                    or asset.get("type") != "authenticated" or asset.get("resource_type") != resource_type):
                raise StorageUnavailable("Cloudinary asset is not an authenticated upload")
            url = cloudinary.utils.private_download_url(
                asset["public_id"], asset.get("format") or "", resource_type=resource_type,
                type="authenticated", expires_at=int(time.time()) + 60,
            )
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
                raise StorageUnavailable("Cloudinary returned an empty upload")
            return result
        except InvalidUpload:
            raise
        except StorageUnavailable:
            raise
        except (cloudinary.exceptions.Error, requests.RequestException, KeyError, TypeError, ValueError) as exc:
            raise StorageUnavailable("Could not retrieve private upload") from exc

    def delete(self, asset_id: str, content_type: str) -> None:
        try:
            resource_type = _resource_type(content_type)
            asset = cloudinary.api.resource_by_asset_id(asset_id, resource_type=resource_type)
            if not isinstance(asset, dict) or asset.get("type") != "authenticated":
                raise StorageUnavailable("Cloudinary asset is not an authenticated upload")
            result = cloudinary.uploader.destroy(
                asset["public_id"], resource_type=resource_type, type="authenticated", invalidate=True,
            )
        except cloudinary.exceptions.Error as exc:
            raise StorageUnavailable("Could not delete private upload") from exc
        if not isinstance(result, dict) or result.get("result") not in {"ok", "not found"}:
            raise StorageUnavailable("Cloudinary did not confirm upload deletion")
