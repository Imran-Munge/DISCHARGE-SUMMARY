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


if __name__ == "__main__":
    unittest.main()
