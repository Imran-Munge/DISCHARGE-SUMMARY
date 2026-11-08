"""Unit tests for document extraction (PDF and DOCX) using synthetic documents."""

from __future__ import annotations

import io
import os
import shutil
import zipfile
import unittest
from uuid import uuid4

from pypdf import PdfReader, PdfWriter
from pypdf.generic import DictionaryObject, NameObject, StreamObject
from docx import Document
from PIL import Image, ImageDraw, ImageFont

from app.services.ai.document_extractor import DocumentExtractorService
from app.services.ai.extraction_contracts import (
    DocumentExtractionResult,
    ExtractionStatus,
    PageExtraction,
)
from app.services.ai.ocr_contracts import OcrResult, OcrWord
from app.services.ai.ocr_interface import OcrServiceInterface
from app.core.config import settings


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


class MockOcrService(OcrServiceInterface):
    """Mock OCR service for testing PDF OCR integration without tesseract."""

    def __init__(self, page_texts: dict[int, str] | None = None, fail_pages: set[int] | None = None):
        self.page_texts = page_texts or {}
        self.fail_pages = fail_pages or set()
        self.call_count = 0

    def ocr_image(self, *, image_bytes: bytes, image_format: str = "PNG") -> OcrResult:
        self.call_count += 1
        # Use call count as page index proxy (each call = one page)
        page_idx = self.call_count
        if page_idx in self.fail_pages:
            return OcrResult(success=False, error="OCR engine failure on this page")
        text = self.page_texts.get(page_idx, "")
        if not text:
            return OcrResult(success=True, text="", warnings=["OCR returned empty text"])
        return OcrResult(success=True, text=text, confidence=85.0)

    def is_available(self) -> bool:
        return True


class TestOcrContracts(unittest.TestCase):
    """Tests for the OcrResult contract."""

    def test_success_ocr_result(self):
        result = OcrResult(
            success=True,
            text="Recognized text",
            confidence=92.5,
        )
        self.assertTrue(result.success)
        self.assertEqual(result.text, "Recognized text")
        self.assertEqual(result.confidence, 92.5)
        self.assertIsNone(result.error)
        self.assertEqual(result.warnings, [])

    def test_failed_ocr_result(self):
        result = OcrResult(
            success=False,
            error="Tesseract not found",
            warnings=["Install tesseract-ocr"],
        )
        self.assertFalse(result.success)
        self.assertEqual(result.text, "")
        self.assertEqual(result.error, "Tesseract not found")

    def test_empty_ocr_result(self):
        result = OcrResult(
            success=True,
            text="",
            warnings=["OCR returned no text"],
        )
        self.assertTrue(result.success)
        self.assertEqual(result.text, "")
        self.assertTrue(result.warnings)


class TestPdfOcrIntegration(unittest.TestCase):
    """Tests for PDF OCR integration with mock OCR service."""

    def setUp(self):
        self.upload_id = uuid4()

    def test_scanned_pdf_with_ocr(self):
        """Scanned PDF (no native text) with mock OCR returning text."""
        pdf_bytes = make_empty_pdf_bytes()
        mock_ocr = MockOcrService(page_texts={1: "Scanned page one text", 2: "Scanned page two text"})
        service = DocumentExtractorService(ocr_service=mock_ocr)

        result = service.extract(
            upload_id=self.upload_id,
            filename="scanned.pdf",
            content_type="application/pdf",
            body=pdf_bytes,
        )

        self.assertEqual(result.status, "success")
        self.assertEqual(result.page_count, 2)
        self.assertEqual(len(result.pages), 2)
        # Both pages should have OCR applied
        self.assertTrue(result.pages[0].ocr_applied)
        self.assertTrue(result.pages[1].ocr_applied)
        self.assertEqual(result.pages[0].text, "Scanned page one text")
        self.assertEqual(result.pages[1].text, "Scanned page two text")
        self.assertIn("Scanned page one text", result.full_text)
        self.assertIn("Scanned page two text", result.full_text)
        # OCR warnings should be present
        self.assertTrue(any("OCR" in w for w in result.warnings))

    def test_mixed_pdf_selectable_and_scanned(self):
        """Mixed PDF: page 1 has selectable text, page 2 needs OCR."""
        # Page 1 has native text, page 2 is blank (scanned)
        pdf_bytes = make_pdf_with_text(["Selectable page text", ""])
        mock_ocr = MockOcrService(page_texts={1: "OCR extracted text from page 2"})
        service = DocumentExtractorService(ocr_service=mock_ocr)

        result = service.extract(
            upload_id=self.upload_id,
            filename="mixed.pdf",
            content_type="application/pdf",
            body=pdf_bytes,
        )

        self.assertEqual(result.status, "success")
        self.assertEqual(result.page_count, 2)
        # Page 1: native text, no OCR
        self.assertFalse(result.pages[0].ocr_applied)
        self.assertEqual(result.pages[0].text, "Selectable page text")
        # Page 2: OCR text
        self.assertTrue(result.pages[1].ocr_applied)
        self.assertEqual(result.pages[1].text, "OCR extracted text from page 2")
        self.assertIn("Selectable page text", result.full_text)
        self.assertIn("OCR extracted text from page 2", result.full_text)

    def test_ocr_returning_empty_text(self):
        """OCR service returns empty text for a page."""
        pdf_bytes = make_empty_pdf_bytes()
        mock_ocr = MockOcrService(page_texts={})  # All pages empty
        service = DocumentExtractorService(ocr_service=mock_ocr)

        result = service.extract(
            upload_id=self.upload_id,
            filename="empty-ocr.pdf",
            content_type="application/pdf",
            body=pdf_bytes,
        )

        self.assertEqual(result.status, "empty")
        self.assertEqual(result.full_text, "")
        # Pages should still be present but with no text
        self.assertEqual(len(result.pages), 2)
        self.assertTrue(result.pages[0].ocr_applied)
        self.assertTrue(result.pages[1].ocr_applied)

    def test_ocr_engine_failure_on_page(self):
        """OCR engine fails on a specific page."""
        pdf_bytes = make_empty_pdf_bytes()
        mock_ocr = MockOcrService(fail_pages={1})  # Fail on first page
        service = DocumentExtractorService(ocr_service=mock_ocr)

        result = service.extract(
            upload_id=self.upload_id,
            filename="ocr-fail.pdf",
            content_type="application/pdf",
            body=pdf_bytes,
        )

        # Page 1: OCR failed, stays empty with error warning
        self.assertFalse(result.pages[0].ocr_applied)
        self.assertEqual(result.pages[0].text, "")
        self.assertTrue(any("OCR failed" in w for w in result.warnings))
        # Page 2: OCR succeeded with empty text
        self.assertTrue(result.pages[1].ocr_applied)

    def test_ocr_service_unavailable(self):
        """PDF extraction when OCR service is not available."""
        pdf_bytes = make_empty_pdf_bytes()
        service = DocumentExtractorService(ocr_service=None)

        result = service.extract(
            upload_id=self.upload_id,
            filename="no-ocr.pdf",
            content_type="application/pdf",
            body=pdf_bytes,
        )

        self.assertEqual(result.status, "empty")
        self.assertEqual(result.full_text, "")
        self.assertEqual(len(result.pages), 2)
        # No pages should have OCR applied
        for page in result.pages:
            self.assertFalse(page.ocr_applied)
        # Warnings should mention no extractable text
        self.assertTrue(any("no extractable text" in w for w in result.warnings))

    def test_normal_pdf_no_ocr_needed(self):
        """Normal PDF with selectable text should not trigger OCR."""
        pdf_bytes = make_pdf_with_text(["Page one text", "Page two text"])
        mock_ocr = MockOcrService()
        service = DocumentExtractorService(ocr_service=mock_ocr)

        result = service.extract(
            upload_id=self.upload_id,
            filename="normal.pdf",
            content_type="application/pdf",
            body=pdf_bytes,
        )

        self.assertEqual(result.status, "success")
        self.assertEqual(result.page_count, 2)
        # No pages should have OCR applied
        for page in result.pages:
            self.assertFalse(page.ocr_applied)
        # OCR service should not have been called
        self.assertEqual(mock_ocr.call_count, 0)

    def test_ocr_page_count_limit(self):
        """OCR is limited to MAX_OCR_PAGES_PER_DOCUMENT pages."""
        # Create a PDF with many blank pages
        writer = PdfWriter()
        for _ in range(60):
            writer.add_blank_page(width=612, height=792)
        buffer = io.BytesIO()
        writer.write(buffer)
        pdf_bytes = buffer.getvalue()

        mock_ocr = MockOcrService(page_texts={i: f"OCR text page {i}" for i in range(1, 61)})
        service = DocumentExtractorService(ocr_service=mock_ocr)

        result = service.extract(
            upload_id=self.upload_id,
            filename="many-pages.pdf",
            content_type="application/pdf",
            body=pdf_bytes,
        )

        # All 60 pages should be present
        self.assertEqual(result.page_count, 60)
        # Pages beyond the limit should remain empty (no OCR applied)
        ocr_pages = [p for p in result.pages if p.ocr_applied]
        self.assertEqual(len(ocr_pages), 50)  # Limited to 50
        non_ocr_pages = [p for p in result.pages if not p.ocr_applied]
        self.assertEqual(len(non_ocr_pages), 10)


class TestTesseractOcrServiceAvailability(unittest.TestCase):
    """Tests for TesseractOcrService availability detection."""

    def test_is_available_returns_bool(self):
        from app.services.ai.tesseract_ocr import TesseractOcrService

        service = TesseractOcrService()
        self.assertIsInstance(service.is_available(), bool)

    def test_ocr_image_when_unavailable(self):
        from app.services.ai.tesseract_ocr import TesseractOcrService

        service = TesseractOcrService()
        result = service.ocr_image(image_bytes=b"fake image data")
        if not service.is_available():
            self.assertFalse(result.success)
            self.assertIsNotNone(result.error)
            self.assertIn("tesseract", result.error.lower())


@unittest.skipUnless(shutil.which("tesseract") and shutil.which("pdftoppm"), "Tesseract and Poppler are required")
class TestConfiguredTesseractPdfFallback(unittest.TestCase):
    def test_scanned_pdf_uses_configured_tesseract_fallback(self):
        from app.services.ai.dependencies import get_document_extractor

        image = Image.new("RGB", (1700, 420), "white")
        draw = ImageDraw.Draw(image)
        font_path = "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"
        font = ImageFont.truetype(font_path, 62) if os.path.exists(font_path) else ImageFont.load_default()
        draw.text((60, 145), "SYNTHETIC CLINICAL REPORT", fill="black", font=font)
        image_pdf = io.BytesIO()
        image.save(image_pdf, format="PDF", resolution=150)

        result = get_document_extractor().extract(
            upload_id=uuid4(), filename="synthetic-scan.pdf",
            content_type="application/pdf", body=image_pdf.getvalue(),
        )

        self.assertEqual(result.status, "success")
        self.assertTrue(result.pages[0].ocr_applied)
        self.assertIn("SYNTHETIC CLINICAL REPORT", result.full_text.upper())


def make_docx_with_tables(
    paragraphs: list[str] | None = None,
    tables: list[list[list[str]]] | None = None,
) -> bytes:
    """Create a synthetic DOCX with paragraphs and/or tables.

    Each table is a list of rows; each row is a list of cell strings.
    Empty strings represent empty cells.
    """
    doc = Document()
    if paragraphs:
        for text in paragraphs:
            doc.add_paragraph(text)
    if tables:
        for table_data in tables:
            if not table_data:
                continue
            num_rows = len(table_data)
            num_cols = max(len(row) for row in table_data) if table_data else 0
            table = doc.add_table(rows=num_rows, cols=num_cols)
            for r_idx, row in enumerate(table_data):
                for c_idx, cell_text in enumerate(row):
                    if c_idx < len(table.columns):
                        table.cell(r_idx, c_idx).text = cell_text
    buffer = io.BytesIO()
    doc.save(buffer)
    return buffer.getvalue()


class TestDocxTableExtraction(unittest.TestCase):
    """Tests for DOCX table extraction with row/column preservation."""

    def setUp(self):
        self.extractor = DocumentExtractorService()

    def test_docx_with_single_table(self):
        docx_bytes = make_docx_with_tables(
            paragraphs=["Admission note"],
            tables=[[["Medication", "Dose", "Route"], ["Metformin", "500 mg", "Oral"]]],
        )
        result = self.extractor.extract(
            upload_id=UPLOAD_ID,
            filename="note.docx",
            content_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
            body=docx_bytes,
        )

        self.assertEqual(result.status, "success")
        self.assertEqual(result.page_count, 1)
        self.assertIn("[TABLE 1: rows=2, cols=3]", result.full_text)
        self.assertIn("[END TABLE 1]", result.full_text)
        self.assertIn("Medication | Dose | Route", result.full_text)
        self.assertIn("Metformin | 500 mg | Oral", result.full_text)
        self.assertIn("Admission note", result.full_text)

    def test_docx_with_multiple_tables(self):
        docx_bytes = make_docx_with_tables(
            tables=[
                [["Medication", "Dose"], ["Aspirin", "81 mg"]],
                [["Lab", "Result"], ["Glucose", "95 mg/dL"]],
            ],
        )
        result = self.extractor.extract(
            upload_id=UPLOAD_ID,
            filename="multi_table.docx",
            content_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
            body=docx_bytes,
        )

        self.assertEqual(result.status, "success")
        self.assertIn("[TABLE 1: rows=2, cols=2]", result.full_text)
        self.assertIn("[TABLE 2: rows=2, cols=2]", result.full_text)
        self.assertIn("Aspirin | 81 mg", result.full_text)
        self.assertIn("Glucose | 95 mg/dL", result.full_text)

    def test_docx_with_empty_cells(self):
        docx_bytes = make_docx_with_tables(
            tables=[[["Medication", "Dose", "Route"], ["Metformin", "", "Oral"], ["", "500 mg", ""]]],
        )
        result = self.extractor.extract(
            upload_id=UPLOAD_ID,
            filename="empty_cells.docx",
            content_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
            body=docx_bytes,
        )

        self.assertEqual(result.status, "success")
        # Empty cells should be preserved as empty between pipes
        self.assertIn("Metformin |  | Oral", result.full_text)
        self.assertIn(" | 500 mg | ", result.full_text)

    def test_docx_medication_table(self):
        docx_bytes = make_docx_with_tables(
            tables=[[["Drug", "Strength", "Frequency"], ["Metformin", "500 mg", "BID"], ["Lisinopril", "10 mg", "QD"]]],
        )
        result = self.extractor.extract(
            upload_id=UPLOAD_ID,
            filename="meds.docx",
            content_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
            body=docx_bytes,
        )

        self.assertEqual(result.status, "success")
        self.assertIn("Metformin | 500 mg | BID", result.full_text)
        self.assertIn("Lisinopril | 10 mg | QD", result.full_text)

    def test_docx_laboratory_table(self):
        docx_bytes = make_docx_with_tables(
            tables=[[["Test", "Result", "Unit", "Reference"], ["Glucose", "95", "mg/dL", "70-99"], ["Creatinine", "1.1", "mg/dL", "0.6-1.3"]]],
        )
        result = self.extractor.extract(
            upload_id=UPLOAD_ID,
            filename="labs.docx",
            content_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
            body=docx_bytes,
        )

        self.assertEqual(result.status, "success")
        self.assertIn("Glucose | 95 | mg/dL | 70-99", result.full_text)
        self.assertIn("Creatinine | 1.1 | mg/dL | 0.6-1.3", result.full_text)

    def test_docx_paragraphs_and_tables_combined(self):
        docx_bytes = make_docx_with_tables(
            paragraphs=["Patient: John Doe", "Admission date: 01/15/2024"],
            tables=[[["Diagnosis", "Code"], ["Type 2 Diabetes", "E11.9"]]],
        )
        result = self.extractor.extract(
            upload_id=UPLOAD_ID,
            filename="combined.docx",
            content_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
            body=docx_bytes,
        )

        self.assertEqual(result.status, "success")
        self.assertIn("Patient: John Doe", result.full_text)
        self.assertIn("Admission date: 01/15/2024", result.full_text)
        self.assertIn("Type 2 Diabetes | E11.9", result.full_text)


class TestOcrWordLevelData(unittest.TestCase):
    """Tests for OCR word-level confidence and bounding boxes."""

    def test_ocr_word_creation(self):
        word = OcrWord(
            text="metformin",
            confidence=92.5,
            left=100,
            top=200,
            width=50,
            height=20,
        )
        self.assertEqual(word.text, "metformin")
        self.assertEqual(word.confidence, 92.5)
        self.assertEqual(word.left, 100)
        self.assertEqual(word.top, 200)
        self.assertEqual(word.width, 50)
        self.assertEqual(word.height, 20)

    def test_ocr_word_invalid_confidence(self):
        """OCR word with -1 confidence (engine cannot assign confidence)."""
        word = OcrWord(
            text="unclear",
            confidence=-1,
            left=0,
            top=0,
            width=10,
            height=10,
        )
        self.assertEqual(word.confidence, -1)

    def test_ocr_result_with_words(self):
        result = OcrResult(
            success=True,
            text="Hello world",
            confidence=85.0,
            words=[
                OcrWord(text="Hello", confidence=90.0, left=0, top=0, width=20, height=10),
                OcrWord(text="world", confidence=80.0, left=25, top=0, width=25, height=10),
            ],
        )
        self.assertTrue(result.success)
        self.assertEqual(len(result.words), 2)
        self.assertEqual(result.words[0].text, "Hello")
        self.assertEqual(result.words[1].confidence, 80.0)

    def test_ocr_result_empty_words_default(self):
        result = OcrResult(success=True, text="test", confidence=50.0)
        self.assertEqual(result.words, [])

    def test_page_extraction_with_ocr_words(self):
        page = PageExtraction(
            page_number=1,
            text="OCR text",
            source_reference=f"upload:{UPLOAD_ID}#page:1",
            ocr_applied=True,
            ocr_words=[
                OcrWord(text="OCR", confidence=90.0, left=0, top=0, width=10, height=10),
                OcrWord(text="text", confidence=85.0, left=15, top=0, width=15, height=10),
            ],
        )
        self.assertTrue(page.ocr_applied)
        self.assertEqual(len(page.ocr_words), 2)
        self.assertEqual(page.ocr_words[0].confidence, 90.0)
        self.assertEqual(page.ocr_words[1].confidence, 85.0)

    def test_page_extraction_ocr_words_default(self):
        page = PageExtraction(
            page_number=1,
            text="Native text",
            source_reference=f"upload:{UPLOAD_ID}#page:1",
            ocr_applied=False,
        )
        self.assertEqual(page.ocr_words, [])

    def test_ocr_result_without_words_field(self):
        """Backward compatibility: OcrResult without words field still works."""
        result = OcrResult(success=True, text="legacy text", confidence=75.0)
        self.assertTrue(result.success)
        self.assertEqual(result.text, "legacy text")
        self.assertEqual(result.confidence, 75.0)
        self.assertEqual(result.words, [])


class TestExtractionContractCompatibility(unittest.TestCase):
    """Tests for extraction contract backward compatibility."""

    def test_document_extraction_result_with_ocr_words(self):
        result = DocumentExtractionResult(
            upload_id=UPLOAD_ID,
            filename="test.pdf",
            content_type="application/pdf",
            status="success",
            pages=[
                PageExtraction(
                    page_number=1,
                    text="Page with OCR",
                    source_reference=f"upload:{UPLOAD_ID}#page:1",
                    ocr_applied=True,
                    ocr_words=[
                        OcrWord(text="Page", confidence=90.0, left=0, top=0, width=10, height=10),
                        OcrWord(text="with", confidence=85.0, left=15, top=0, width=15, height=10),
                        OcrWord(text="OCR", confidence=80.0, left=35, top=0, width=10, height=10),
                    ],
                )
            ],
            full_text="Page with OCR",
            page_count=1,
        )
        self.assertEqual(result.status, "success")
        self.assertEqual(len(result.pages), 1)
        self.assertTrue(result.pages[0].ocr_applied)
        self.assertEqual(len(result.pages[0].ocr_words), 3)
        self.assertEqual(result.pages[0].ocr_words[1].confidence, 85.0)

    def test_page_extraction_without_ocr_words(self):
        """PageExtraction without ocr_words still works (backward compat)."""
        page = PageExtraction(
            page_number=1,
            text="Native text",
            source_reference=f"upload:{UPLOAD_ID}#page:1",
        )
        self.assertFalse(page.ocr_applied)
        self.assertEqual(page.ocr_words, [])


# ============================================================================
# Phase 3A: Document Processing Safety Tests
# ============================================================================


def make_encrypted_pdf_bytes() -> bytes:
    """Create a synthetic password-protected PDF."""
    writer = PdfWriter()
    writer.add_blank_page(width=612, height=792)
    writer.encrypt(user_password="testpass", owner_password="ownerpass")
    buffer = io.BytesIO()
    writer.write(buffer)
    return buffer.getvalue()


def make_multi_page_pdf(num_pages: int) -> bytes:
    """Create a synthetic PDF with the given number of text pages."""
    return make_pdf_with_text([f"Page {i} content" for i in range(1, num_pages + 1)])


def make_zip_bomb_docx_bytes(num_entries: int = 2000) -> bytes:
    """Create a DOCX-like ZIP with many entries (simulating a zip bomb)."""
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as zf:
        for i in range(num_entries):
            zf.writestr(f"file_{i}.txt", "x" * 100)
    return buffer.getvalue()


def make_large_uncompressed_docx_bytes() -> bytes:
    """Create a DOCX-like ZIP with large uncompressed content."""
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as zf:
        zf.writestr("word/document.xml", "x" * (60 * 1024 * 1024))  # 60 MB uncompressed
    return buffer.getvalue()


def make_high_compression_docx_bytes() -> bytes:
    """Create a DOCX-like ZIP with suspicious compression ratio."""
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as zf:
        # Highly compressible data: lots of repeated zeros
        zf.writestr("word/document.xml", b"\x00" * (10 * 1024 * 1024))  # 10 MB compressed to ~few KB
    return buffer.getvalue()


class TestEncryptedPdfHandling(unittest.TestCase):
    """Tests for encrypted/password-protected PDF detection."""

    def setUp(self):
        self.extractor = DocumentExtractorService()

    def test_encrypted_pdf_returns_unsupported_not_corrupted(self):
        """Encrypted PDFs must return status 'unsupported', not 'corrupted'."""
        result = self.extractor.extract(
            upload_id=UPLOAD_ID,
            filename="encrypted.pdf",
            content_type="application/pdf",
            body=make_encrypted_pdf_bytes(),
        )

        self.assertEqual(result.status, "unsupported")
        self.assertTrue(result.errors)
        self.assertIn("password", result.errors[0].lower())
        self.assertNotEqual(result.status, "corrupted")
        self.assertTrue(result.warnings)

    def test_corrupted_pdf_still_returns_corrupted(self):
        """Truly corrupted PDFs still return status 'corrupted'."""
        result = self.extractor.extract(
            upload_id=UPLOAD_ID,
            filename="bad.pdf",
            content_type="application/pdf",
            body=b"not a real pdf file at all",
        )

        self.assertEqual(result.status, "corrupted")
        self.assertTrue(result.errors)


class TestPdfPageCountLimit(unittest.TestCase):
    """Tests for PDF maximum page count enforcement."""

    def setUp(self):
        self.extractor = DocumentExtractorService()

    def test_pdf_over_page_limit_returns_unsupported(self):
        """PDFs exceeding MAX_PDF_PAGES_PER_DOCUMENT return 'unsupported'."""
        # Temporarily lower the limit for this test
        original_limit = settings.MAX_PDF_PAGES_PER_DOCUMENT
        settings.MAX_PDF_PAGES_PER_DOCUMENT = 3
        try:
            result = self.extractor.extract(
                upload_id=UPLOAD_ID,
                filename="large.pdf",
                content_type="application/pdf",
                body=make_multi_page_pdf(5),
            )
            self.assertEqual(result.status, "unsupported")
            self.assertTrue(result.errors)
            self.assertIn("pages", result.errors[0].lower())
        finally:
            settings.MAX_PDF_PAGES_PER_DOCUMENT = original_limit

    def test_pdf_under_page_limit_succeeds(self):
        """PDFs under the page limit extract normally."""
        original_limit = settings.MAX_PDF_PAGES_PER_DOCUMENT
        settings.MAX_PDF_PAGES_PER_DOCUMENT = 10
        try:
            result = self.extractor.extract(
                upload_id=UPLOAD_ID,
                filename="small.pdf",
                content_type="application/pdf",
                body=make_multi_page_pdf(2),
            )
            self.assertEqual(result.status, "success")
            self.assertEqual(result.page_count, 2)
        finally:
            settings.MAX_PDF_PAGES_PER_DOCUMENT = original_limit


class TestPdfExtractionTimeout(unittest.TestCase):
    """Tests for PDF total extraction deadline."""

    def setUp(self):
        self.extractor = DocumentExtractorService()

    def test_extraction_deadline_setting_is_used(self):
        """The extraction deadline setting is read and applied without crashing."""
        original_limit = settings.MAX_PDF_EXTRACTION_SECONDS
        settings.MAX_PDF_EXTRACTION_SECONDS = 0.001
        try:
            result = self.extractor.extract(
                upload_id=UPLOAD_ID,
                filename="slow.pdf",
                content_type="application/pdf",
                body=make_multi_page_pdf(5),
            )
            # Extraction should not crash with a very small deadline
            self.assertIn(result.status, ("success", "empty"))
        finally:
            settings.MAX_PDF_EXTRACTION_SECONDS = original_limit


class TestDocxZipBombProtection(unittest.TestCase):
    """Tests for DOCX ZIP archive safety limits."""

    def setUp(self):
        self.extractor = DocumentExtractorService()

    def test_docx_excessive_entries_rejected(self):
        """DOCX with too many ZIP entries is rejected."""
        original_limit = settings.DOCX_MAX_ZIP_ENTRIES
        settings.DOCX_MAX_ZIP_ENTRIES = 100
        try:
            result = self.extractor.extract(
                upload_id=UPLOAD_ID,
                filename="bomb.docx",
                content_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
                body=make_zip_bomb_docx_bytes(2000),
            )
            self.assertEqual(result.status, "corrupted")
            self.assertTrue(result.errors)
            self.assertIn("entries", result.errors[0].lower())
        finally:
            settings.DOCX_MAX_ZIP_ENTRIES = original_limit

    def test_docx_excessive_uncompressed_size_rejected(self):
        """DOCX with excessive uncompressed size is rejected."""
        original_limit = settings.DOCX_MAX_UNCOMPRESSED_BYTES
        settings.DOCX_MAX_UNCOMPRESSED_BYTES = 1024  # 1 KB
        try:
            result = self.extractor.extract(
                upload_id=UPLOAD_ID,
                filename="large.docx",
                content_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
                body=make_large_uncompressed_docx_bytes(),
            )
            self.assertEqual(result.status, "corrupted")
            self.assertTrue(result.errors)
            self.assertIn("size", result.errors[0].lower())
        finally:
            settings.DOCX_MAX_UNCOMPRESSED_BYTES = original_limit

    def test_docx_high_compression_ratio_rejected(self):
        """DOCX with suspicious compression ratio is rejected."""
        original_limit = settings.DOCX_MAX_COMPRESSION_RATIO
        settings.DOCX_MAX_COMPRESSION_RATIO = 10.0
        try:
            result = self.extractor.extract(
                upload_id=UPLOAD_ID,
                filename="compressed.docx",
                content_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
                body=make_high_compression_docx_bytes(),
            )
            self.assertEqual(result.status, "corrupted")
            self.assertTrue(result.errors)
            self.assertIn("ratio", result.errors[0].lower())
        finally:
            settings.DOCX_MAX_COMPRESSION_RATIO = original_limit

    def test_normal_docx_still_works(self):
        """Normal DOCX files still extract correctly after safety checks."""
        result = self.extractor.extract(
            upload_id=UPLOAD_ID,
            filename="normal.docx",
            content_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
            body=make_docx_bytes(["Hello world"]),
        )
        self.assertEqual(result.status, "success")
        self.assertIn("Hello world", result.full_text)


class TestPipelineFailureContinuation(unittest.TestCase):
    """Tests that pipeline continues when one document fails."""

    def setUp(self):
        self.extractor = DocumentExtractorService()

    def test_encrypted_and_normal_docx_processed_independently(self):
        """An encrypted PDF should not prevent a normal DOCX from being extracted."""
        # Extract encrypted PDF - should fail with 'unsupported'
        encrypted_result = self.extractor.extract(
            upload_id=UPLOAD_ID,
            filename="encrypted.pdf",
            content_type="application/pdf",
            body=make_encrypted_pdf_bytes(),
        )
        self.assertEqual(encrypted_result.status, "unsupported")

        # Extract normal DOCX - should succeed
        docx_result = self.extractor.extract(
            upload_id=uuid4(),
            filename="normal.docx",
            content_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
            body=make_docx_bytes(["Patient DOB: 01/15/1980"]),
        )
        self.assertEqual(docx_result.status, "success")
        self.assertIn("01/15/1980", docx_result.full_text)


if __name__ == "__main__":
    unittest.main()
