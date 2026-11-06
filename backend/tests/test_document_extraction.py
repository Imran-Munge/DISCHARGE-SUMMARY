"""Unit tests for document extraction (PDF and DOCX) using synthetic documents."""

from __future__ import annotations

import io
import unittest
from uuid import uuid4

from pypdf import PdfReader, PdfWriter
from pypdf.generic import DictionaryObject, NameObject, StreamObject
from docx import Document

from app.services.ai.document_extractor import DocumentExtractorService
from app.services.ai.extraction_contracts import DocumentExtractionResult, ExtractionStatus


def make_docx_bytes(paragraphs: list[str]) -> bytes:
    """Create a synthetic DOCX with the given paragraphs."""
    doc = Document()
    for text in paragraphs:
        doc.add_paragraph(text)
    buffer = io.BytesIO()
    doc.save(buffer)
    return buffer.getvalue()


def make_empty_docx_bytes() -> bytes:
    """Create a synthetic DOCX with no text."""
    doc = Document()
    buffer = io.BytesIO()
    doc.save(buffer)
    return buffer.getvalue()


def make_pdf_with_text(pages_text: list[str]) -> bytes:
    """Create a synthetic PDF with extractable text on each page."""
    writer = PdfWriter()

    # Shared font resource for all pages
    font_dict = DictionaryObject()
    font_dict[NameObject("/Type")] = NameObject("/Font")
    font_dict[NameObject("/Subtype")] = NameObject("/Type1")
    font_dict[NameObject("/BaseFont")] = NameObject("/Helvetica")
    font_dict[NameObject("/Encoding")] = NameObject("/WinAnsiEncoding")
    font_ref = writer._add_object(font_dict)

    font_resources = DictionaryObject()
    font_resources[NameObject("/F1")] = font_ref

    resources = DictionaryObject()
    resources[NameObject("/Font")] = font_resources
    resources_ref = writer._add_object(resources)

    for text in pages_text:
        page = writer.add_blank_page(width=612, height=792)

        # Build content stream: BT /F1 12 Tf 72 720 Td (text) Tj ET
        content_bytes = (
            b"BT /F1 12 Tf 72 720 Td (" + text.encode("latin-1") + b") Tj ET"
        )
        stream = StreamObject()
        stream.set_data(content_bytes)
        content_ref = writer._add_object(stream)
        page[NameObject("/Contents")] = content_ref
        page[NameObject("/Resources")] = resources_ref

    buffer = io.BytesIO()
    writer.write(buffer)
    return buffer.getvalue()


def make_empty_pdf_bytes() -> bytes:
    """Create a synthetic PDF with blank pages (no extractable text)."""
    writer = PdfWriter()
    writer.add_blank_page(width=612, height=792)
    writer.add_blank_page(width=612, height=792)
    buffer = io.BytesIO()
    writer.write(buffer)
    return buffer.getvalue()


UPLOAD_ID = uuid4()


class TestExtractionContracts(unittest.TestCase):
    """Tests for the DocumentExtractionResult contract."""

    def test_success_result_has_pages_and_full_text(self):
        result = DocumentExtractionResult(
            upload_id=UPLOAD_ID,
            filename="test.pdf",
            content_type="application/pdf",
            status="success",
            pages=[
                {"page_number": 1, "text": "Hello world", "source_reference": f"upload:{UPLOAD_ID}#page:1"},
            ],
            full_text="Hello world",
            page_count=1,
        )
        self.assertEqual(result.status, "success")
        self.assertEqual(result.page_count, 1)
        self.assertEqual(len(result.pages), 1)
        self.assertEqual(result.pages[0].page_number, 1)
        self.assertEqual(result.pages[0].text, "Hello world")
        self.assertIn("upload:", result.pages[0].source_reference)

    def test_empty_result(self):
        result = DocumentExtractionResult(
            upload_id=UPLOAD_ID,
            filename="empty.pdf",
            content_type="application/pdf",
            status="empty",
            pages=[],
            full_text="",
            page_count=0,
            warnings=["PDF contains no pages"],
        )
        self.assertEqual(result.status, "empty")
        self.assertEqual(result.page_count, 0)
        self.assertTrue(result.warnings)

    def test_corrupted_result(self):
        result = DocumentExtractionResult(
            upload_id=UPLOAD_ID,
            filename="bad.pdf",
            content_type="application/pdf",
            status="corrupted",
            errors=["PDF could not be parsed"],
        )
        self.assertEqual(result.status, "corrupted")
        self.assertTrue(result.errors)

    def test_unsupported_result(self):
        result = DocumentExtractionResult(
            upload_id=UPLOAD_ID,
            filename="image.png",
            content_type="image/png",
            status="unsupported",
            errors=["Unsupported document content type: image/png"],
        )
        self.assertEqual(result.status, "unsupported")
        self.assertTrue(result.errors)


class TestPdfExtractor(unittest.TestCase):
    """Tests for PDF text extraction."""

    def setUp(self):
        self.extractor = DocumentExtractorService()

    def test_normal_pdf_extraction(self):
        pdf_bytes = make_pdf_with_text(["Patient admission note", "Discharge summary"])
        result = self.extractor.extract(
            upload_id=UPLOAD_ID,
            filename="admission.pdf",
            content_type="application/pdf",
            body=pdf_bytes,
        )

        self.assertIsInstance(result, DocumentExtractionResult)
        self.assertEqual(result.content_type, "application/pdf")
        self.assertEqual(result.filename, "admission.pdf")
        self.assertEqual(result.upload_id, UPLOAD_ID)
        self.assertEqual(result.status, "success")
        self.assertEqual(result.page_count, 2)
        self.assertEqual(len(result.pages), 2)
        self.assertEqual(result.pages[0].page_number, 1)
        self.assertEqual(result.pages[1].page_number, 2)
        self.assertIn(f"upload:{UPLOAD_ID}", result.pages[0].source_reference)
        self.assertIn("#page:1", result.pages[0].source_reference)
        self.assertIn("#page:2", result.pages[1].source_reference)

    def test_multi_page_pdf(self):
        pdf_bytes = make_pdf_with_text(["Page one text", "Page two text", "Page three text"])
        result = self.extractor.extract(
            upload_id=UPLOAD_ID,
            filename="multi.pdf",
            content_type="application/pdf",
            body=pdf_bytes,
        )
        self.assertEqual(result.status, "success")
        self.assertEqual(result.page_count, 3)
        self.assertEqual(len(result.pages), 3)
        self.assertIn("Page one text", result.full_text)
        self.assertIn("Page two text", result.full_text)
        self.assertIn("Page three text", result.full_text)

    def test_empty_pdf(self):
        pdf_bytes = make_empty_pdf_bytes()
        result = self.extractor.extract(
            upload_id=UPLOAD_ID,
            filename="empty.pdf",
            content_type="application/pdf",
            body=pdf_bytes,
        )
        self.assertEqual(result.status, "empty")
        self.assertEqual(result.page_count, 2)
        self.assertEqual(result.full_text, "")
        self.assertTrue(result.warnings)

    def test_corrupted_pdf(self):
        result = self.extractor.extract(
            upload_id=UPLOAD_ID,
            filename="corrupted.pdf",
            content_type="application/pdf",
            body=b"not a pdf file at all",
        )
        self.assertEqual(result.status, "corrupted")
        self.assertTrue(result.errors)
        self.assertEqual(result.page_count, 0)
        self.assertEqual(result.full_text, "")

    def test_empty_bytes_pdf(self):
        result = self.extractor.extract(
            upload_id=UPLOAD_ID,
            filename="empty.pdf",
            content_type="application/pdf",
            body=b"",
        )
        self.assertEqual(result.status, "corrupted")


class TestDocxExtractor(unittest.TestCase):
    """Tests for DOCX text extraction."""

    def setUp(self):
        self.extractor = DocumentExtractorService()

    def test_normal_docx_extraction(self):
        docx_bytes = make_docx_bytes(["Patient admission note", "Discharge summary section"])
        result = self.extractor.extract(
            upload_id=UPLOAD_ID,
            filename="note.docx",
            content_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
            body=docx_bytes,
        )

        self.assertIsInstance(result, DocumentExtractionResult)
        self.assertEqual(result.status, "success")
        self.assertEqual(result.page_count, 1)
        self.assertEqual(len(result.pages), 1)
        self.assertEqual(result.pages[0].page_number, 1)
        self.assertIn("Patient admission note", result.full_text)
        self.assertIn("Discharge summary section", result.full_text)
        self.assertIn(f"upload:{UPLOAD_ID}", result.pages[0].source_reference)

    def test_empty_docx(self):
        docx_bytes = make_empty_docx_bytes()
        result = self.extractor.extract(
            upload_id=UPLOAD_ID,
            filename="empty.docx",
            content_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
            body=docx_bytes,
        )
        self.assertEqual(result.status, "empty")
        self.assertEqual(result.page_count, 0)
        self.assertEqual(result.full_text, "")
        self.assertTrue(result.warnings)

    def test_corrupted_docx(self):
        result = self.extractor.extract(
            upload_id=UPLOAD_ID,
            filename="corrupted.docx",
            content_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
            body=b"not a docx file",
        )
        self.assertEqual(result.status, "corrupted")
        self.assertTrue(result.errors)
        self.assertEqual(result.page_count, 0)
        self.assertEqual(result.full_text, "")


class TestUnsupportedAndEdgeCases(unittest.TestCase):
    """Tests for unsupported file types and edge cases."""

    def setUp(self):
        self.extractor = DocumentExtractorService()

    def test_unsupported_content_type(self):
        result = self.extractor.extract(
            upload_id=UPLOAD_ID,
            filename="image.png",
            content_type="image/png",
            body=b"\x89PNG\r\n\x1a\n",
        )
        self.assertEqual(result.status, "unsupported")
        self.assertTrue(result.errors)
        self.assertEqual(result.page_count, 0)

    def test_unsupported_text_type(self):
        result = self.extractor.extract(
            upload_id=UPLOAD_ID,
            filename="notes.txt",
            content_type="text/plain",
            body=b"just some text",
        )
        self.assertEqual(result.status, "unsupported")

    def test_source_reference_format(self):
        pdf_bytes = make_pdf_with_text(["Test document text"])
        result = self.extractor.extract(
            upload_id=UPLOAD_ID,
            filename="test.pdf",
            content_type="application/pdf",
            body=pdf_bytes,
        )
        self.assertEqual(result.status, "success")
        ref = result.pages[0].source_reference
        self.assertTrue(ref.startswith(f"upload:{UPLOAD_ID}"))
        self.assertIn("#page:1", ref)


if __name__ == "__main__":
    unittest.main()
