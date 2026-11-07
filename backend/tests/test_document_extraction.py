"""Unit tests for document extraction (PDF and DOCX) using synthetic documents."""

from __future__ import annotations

import io
import os
import shutil
import unittest
from uuid import uuid4

from pypdf import PdfReader, PdfWriter
from pypdf.generic import DictionaryObject, NameObject, StreamObject
from docx import Document
from PIL import Image, ImageDraw, ImageFont

from app.services.ai.document_extractor import DocumentExtractorService
from app.services.ai.extraction_contracts import DocumentExtractionResult, ExtractionStatus
from app.services.ai.ocr_contracts import OcrResult
from app.services.ai.ocr_interface import OcrServiceInterface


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


if __name__ == "__main__":
    unittest.main()
