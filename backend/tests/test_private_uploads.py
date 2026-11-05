import io
import unittest
import zipfile

from app.services.storage import DOCX, XLSX, InvalidUpload, PrivateS3Storage


def office_bytes(kind: str) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("[Content_Types].xml", "synthetic")
        if kind == "docx":
            archive.writestr("word/document.xml", "synthetic document")
        else:
            archive.writestr("xl/workbook.xml", "synthetic workbook")
    return buffer.getvalue()


class PrivateUploadValidationTests(unittest.TestCase):
    def test_pdf_signature_is_checked(self):
        PrivateS3Storage._validate_file_signature("application/pdf", b"%PDF-1.7 synthetic")
        with self.assertRaises(InvalidUpload):
            PrivateS3Storage._validate_file_signature("application/pdf", b"not a pdf")

    def test_office_container_signatures_are_checked(self):
        PrivateS3Storage._validate_file_signature(DOCX, office_bytes("docx"))
        PrivateS3Storage._validate_file_signature(XLSX, office_bytes("xlsx"))
        with self.assertRaises(InvalidUpload):
            PrivateS3Storage._validate_file_signature(DOCX, office_bytes("xlsx"))

    def test_invalid_zip_and_unsupported_type_are_rejected(self):
        with self.assertRaises(InvalidUpload):
            PrivateS3Storage._validate_file_signature(DOCX, b"PK but not a zip")
        with self.assertRaises(InvalidUpload):
            PrivateS3Storage._validate_file_signature("application/octet-stream", b"data")

    def test_audio_signatures_are_checked_for_supported_optional_formats(self):
        samples = {
            "audio/mpeg": b"ID3\x04\x00\x00synthetic audio",
            "audio/wav": b"RIFF\x00\x00\x00\x00WAVEfmt ",
            "audio/mp4": b"\x00\x00\x00\x18ftypM4A ",
            "audio/webm": b"\x1a\x45\xdf\xa3synthetic audio",
            "audio/ogg": b"OggSsynthetic audio",
        }
        for content_type, sample in samples.items():
            with self.subTest(content_type=content_type):
                PrivateS3Storage._validate_file_signature(content_type, sample)
                with self.assertRaises(InvalidUpload):
                    PrivateS3Storage._validate_file_signature(content_type, b"not an audio file")


if __name__ == "__main__":
    unittest.main()
