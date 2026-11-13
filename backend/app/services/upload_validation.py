import io
import zipfile


DOCX = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
XLSX = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
ALLOWED_CONTENT_TYPES = {"application/pdf", DOCX, XLSX}
IMAGE_CONTENT_TYPES = {"image/png", "image/jpeg", "image/tiff", "image/webp"}
ALLOWED_CONTENT_TYPES |= IMAGE_CONTENT_TYPES
AUDIO_CONTENT_TYPES = {"audio/mpeg", "audio/wav", "audio/mp4", "audio/webm", "audio/ogg"}
ALLOWED_CONTENT_TYPES |= AUDIO_CONTENT_TYPES


class StorageUnavailable(Exception):
    pass


class InvalidUpload(Exception):
    pass


def validate_file_signature(content_type: str, body: bytes) -> None:
    if content_type == "application/pdf":
        if not body.startswith(b"%PDF-"):
            raise InvalidUpload("File content does not match PDF type")
        return
    if content_type.startswith("image/"):
        signatures = {
            "image/png": body.startswith(b"\x89PNG\r\n\x1a\n"),
            "image/jpeg": body.startswith(b"\xff\xd8\xff"),
            "image/tiff": body.startswith((b"II*\x00", b"MM\x00*")),
            "image/webp": len(body) >= 12 and body[:4] == b"RIFF" and body[8:12] == b"WEBP",
        }
        if not signatures.get(content_type, False):
            raise InvalidUpload("File content does not match image type")
        return
    if content_type == "audio/mpeg":
        valid = body.startswith(b"ID3") or (len(body) >= 2 and body[0] == 0xFF and body[1] & 0xE0 == 0xE0)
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
