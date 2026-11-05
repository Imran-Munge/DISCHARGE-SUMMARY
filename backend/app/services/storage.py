from __future__ import annotations

import base64
import hashlib
import io
import zipfile
from dataclasses import dataclass
from uuid import UUID

import boto3
from botocore.exceptions import BotoCoreError, ClientError

from app.core.config import settings

DOCX = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
XLSX = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
ALLOWED_CONTENT_TYPES = {"application/pdf", DOCX, XLSX}
AUDIO_CONTENT_TYPES = {"audio/mpeg", "audio/wav", "audio/mp4", "audio/webm", "audio/ogg"}
ALLOWED_CONTENT_TYPES |= AUDIO_CONTENT_TYPES


class StorageUnavailable(Exception):
    pass


class InvalidUpload(Exception):
    pass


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
        if content_type == "application/pdf":
            if not body.startswith(b"%PDF-"):
                raise InvalidUpload("File content does not match PDF type")
            return
        if content_type == "audio/mpeg":
            valid = body.startswith(b"ID3") or (
                len(body) >= 2 and body[0] == 0xFF and body[1] & 0xE0 == 0xE0
            )
            if not valid:
                raise InvalidUpload("File content does not match MPEG audio type")
            return
        if content_type == "audio/wav":
            if len(body) < 12 or body[:4] != b"RIFF" or body[8:12] != b"WAVE":
                raise InvalidUpload("File content does not match WAV audio type")
            return
        if content_type == "audio/mp4":
            if len(body) < 8 or body[4:8] != b"ftyp":
                raise InvalidUpload("File content does not match MP4 audio type")
            return
        if content_type == "audio/webm":
            if not body.startswith(b"\x1a\x45\xdf\xa3"):
                raise InvalidUpload("File content does not match WebM audio type")
            return
        if content_type == "audio/ogg":
            if not body.startswith(b"OggS"):
                raise InvalidUpload("File content does not match Ogg audio type")
            return
        if content_type not in {DOCX, XLSX}:
            raise InvalidUpload("Unsupported file type")
        try:
            with zipfile.ZipFile(io.BytesIO(body)) as archive:
                names = set(archive.namelist())
                entries = archive.infolist()
                if len(entries) > 10_000:
                    raise InvalidUpload("Office document archive has too many entries")
                total_size = sum(item.file_size for item in entries)
                if total_size > 100 * 1024 * 1024 or total_size > max(len(body), 1) * 100:
                    raise InvalidUpload("Office document archive exceeds safe expansion limits")
                if "[Content_Types].xml" not in names:
                    raise InvalidUpload("Invalid Office document container")
                if content_type == DOCX and "word/document.xml" not in names:
                    raise InvalidUpload("File content does not match DOCX type")
                if content_type == XLSX and "xl/workbook.xml" not in names:
                    raise InvalidUpload("File content does not match XLSX type")
        except zipfile.BadZipFile as exc:
            raise InvalidUpload("Invalid Office document container") from exc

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
