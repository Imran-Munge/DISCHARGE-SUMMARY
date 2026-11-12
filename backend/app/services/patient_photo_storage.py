from __future__ import annotations

import io
import time
from uuid import UUID, uuid4

import cloudinary
import cloudinary.api
import cloudinary.uploader
import cloudinary.utils
import requests

from app.core.config import settings
from app.services.storage import InvalidUpload, StorageUnavailable

PATIENT_PHOTO_TYPES = {"image/jpeg", "image/png", "image/webp"}
PATIENT_PHOTO_MAX_BYTES = 5 * 1024 * 1024
FORMAT_TO_CONTENT_TYPE = {"jpg": "image/jpeg", "jpeg": "image/jpeg", "png": "image/png", "webp": "image/webp"}


class CloudinaryPatientPhotoStorage:
    """Private Cloudinary adapter for authenticated patient photo assets."""

    def __init__(self) -> None:
        if not all((settings.CLOUDINARY_CLOUD_NAME, settings.CLOUDINARY_API_KEY, settings.CLOUDINARY_API_SECRET)):
            raise StorageUnavailable("Private patient photo storage is not configured")
        cloudinary.config(
            cloud_name=settings.CLOUDINARY_CLOUD_NAME,
            api_key=settings.CLOUDINARY_API_KEY,
            api_secret=settings.CLOUDINARY_API_SECRET,
            secure=True,
        )

    @staticmethod
    def validate_patient_photo(content_type: str, body: bytes) -> None:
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

    def store_patient_photo(self, tenant_id: UUID, patient_id: UUID, content_type: str, body: bytes) -> str:
        self.validate_patient_photo(content_type, body)
        public_id = f"patient-photos/{tenant_id}/{patient_id}/{uuid4().hex}"
        try:
            result = cloudinary.uploader.upload(
                io.BytesIO(body),
                resource_type="image",
                type="authenticated",
                public_id=public_id,
                overwrite=False,
                unique_filename=False,
                transformation={"width": 512, "height": 512, "crop": "limit", "quality": "auto:good"},
                timeout=30,
            )
        except cloudinary.exceptions.Error as exc:
            raise StorageUnavailable("Could not store private patient photo") from exc
        asset_id = result.get("asset_id") if isinstance(result, dict) else None
        if not asset_id or result.get("type") != "authenticated":
            raise StorageUnavailable("Cloudinary did not confirm an authenticated patient photo")
        return asset_id

    def read_private_object(self, asset_id: str) -> tuple[bytes, str]:
        try:
            asset = cloudinary.api.resource_by_asset_id(asset_id, resource_type="image")
            if (
                not isinstance(asset, dict)
                or asset.get("asset_id") != asset_id
                or asset.get("type") != "authenticated"
                or asset.get("resource_type") != "image"
            ):
                raise StorageUnavailable("Cloudinary asset is not an authenticated patient photo")
            content_type = FORMAT_TO_CONTENT_TYPE.get(str(asset.get("format", "")).lower())
            public_id = asset.get("public_id")
            if not content_type or not public_id:
                raise StorageUnavailable("Cloudinary patient photo metadata is invalid")
            url = cloudinary.utils.private_download_url(
                public_id,
                str(asset["format"]).lower(),
                resource_type="image",
                type="authenticated",
                expires_at=int(time.time()) + 60,
            )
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
        except StorageUnavailable:
            raise
        except (cloudinary.exceptions.Error, requests.RequestException, KeyError, TypeError, ValueError) as exc:
            raise StorageUnavailable("Could not retrieve private patient photo") from exc

    def delete_private_object(self, asset_id: str) -> None:
        try:
            result = cloudinary.api.delete_resources_by_asset_ids([asset_id], invalidate=True)
        except cloudinary.exceptions.Error as exc:
            raise StorageUnavailable("Could not delete private patient photo") from exc
        deleted = result.get("deleted", {}) if isinstance(result, dict) else {}
        if not any(status == "deleted" for status in deleted.values()):
            raise StorageUnavailable("Cloudinary did not confirm patient photo deletion")
