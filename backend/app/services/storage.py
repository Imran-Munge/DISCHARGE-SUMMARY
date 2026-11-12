from __future__ import annotations

import base64
import hashlib
from dataclasses import dataclass
from uuid import UUID

import boto3
from botocore.exceptions import BotoCoreError, ClientError

from app.core.config import settings
from app.services.upload_validation import (
    ALLOWED_CONTENT_TYPES, AUDIO_CONTENT_TYPES, DOCX, XLSX, InvalidUpload,
    StorageUnavailable, validate_file_signature,
)

@dataclass(frozen=True)
class UploadGrant:
    storage_key: str
    url: str
    headers: dict[str, str]


class PrivateS3Storage:
    """Private S3 upload storage; credentials come from boto3's normal credential chain."""

    def __init__(self) -> None:
        if not settings.UPLOAD_BUCKET:
            raise StorageUnavailable("Private object storage is not configured")
        self.bucket = settings.UPLOAD_BUCKET
        self.client = boto3.client("s3", region_name=settings.UPLOAD_REGION)
        try:
            access = self.client.get_public_access_block(Bucket=self.bucket)["PublicAccessBlockConfiguration"]
        except (BotoCoreError, ClientError, KeyError) as exc:
            raise StorageUnavailable("Private object storage is not correctly configured") from exc
        required_block_settings = (
            "BlockPublicAcls",
            "IgnorePublicAcls",
            "BlockPublicPolicy",
            "RestrictPublicBuckets",
        )
        if not all(access.get(setting) is True for setting in required_block_settings):
            raise StorageUnavailable("Private object storage is not correctly configured")

    def create_upload_grant(
        self,
        tenant_id: UUID,
        upload_id: UUID,
        content_type: str,
        size_bytes: int,
        checksum_sha256: str,
    ) -> UploadGrant:
        storage_key = f"quarantine/{tenant_id}/{upload_id}"
        params = {
            "Bucket": self.bucket,
            "Key": storage_key,
            "ContentType": content_type,
            "ContentLength": size_bytes,
            "ChecksumSHA256": checksum_sha256,
            "ServerSideEncryption": "aws:kms",
        }
        if settings.UPLOAD_KMS_KEY_ID:
            params["SSEKMSKeyId"] = settings.UPLOAD_KMS_KEY_ID
        try:
            url = self.client.generate_presigned_url(
                "put_object", Params=params, ExpiresIn=settings.UPLOAD_URL_TTL_SECONDS
            )
        except (BotoCoreError, ClientError) as exc:
            raise StorageUnavailable("Could not prepare private upload") from exc
        headers = {
            "Content-Type": content_type,
            "x-amz-checksum-sha256": checksum_sha256,
            "x-amz-server-side-encryption": "aws:kms",
        }
        if settings.UPLOAD_KMS_KEY_ID:
            headers["x-amz-server-side-encryption-aws-kms-key-id"] = settings.UPLOAD_KMS_KEY_ID
        return UploadGrant(storage_key, url, headers)

    def verify_uploaded_object(self, storage_key: str, expected_type: str, expected_size: int, expected_checksum: str) -> None:
        try:
            result = self.client.head_object(Bucket=self.bucket, Key=storage_key, ChecksumMode="ENABLED")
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

    def create_download_url(self, storage_key: str) -> str:
        try:
            return self.client.generate_presigned_url(
                "get_object",
                Params={
                    "Bucket": self.bucket,
                    "Key": storage_key,
                    "ResponseContentDisposition": "attachment",
                    "ResponseContentType": "application/octet-stream",
                },
                ExpiresIn=settings.UPLOAD_URL_TTL_SECONDS,
            )
        except (BotoCoreError, ClientError) as exc:
            raise StorageUnavailable("Could not prepare private download") from exc
