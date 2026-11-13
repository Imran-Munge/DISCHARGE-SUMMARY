from __future__ import annotations

import unittest
import zipfile
from io import BytesIO
from uuid import uuid4
from unittest.mock import MagicMock

from PIL import Image

from app.services.ai.document_extractor import DocumentExtractorService
from app.services.ai.ocr_contracts import OcrResult


class ImageAndXlsxExtractionTests(unittest.TestCase):
    def test_image_uses_ocr_and_keeps_page_reference_and_content_type(self):
        image = Image.new("RGB", (40, 30), "white")
        raw = BytesIO()
        image.save(raw, format="PNG")
        ocr = MagicMock()
        ocr.is_available.return_value = True
        ocr.ocr_image.return_value = OcrResult(success=True, text="Synthetic clinical note")
        upload_id = uuid4()
        result = DocumentExtractorService(ocr_service=ocr).extract(
            upload_id=upload_id, filename="note.png", content_type="image/png", body=raw.getvalue(),
        )
        self.assertEqual(result.status, "success")
        self.assertEqual(result.content_type, "image/png")
        self.assertEqual(result.pages[0].source_reference, f"upload:{upload_id}#page:1")
        self.assertTrue(result.pages[0].ocr_applied)
        ocr.ocr_image.assert_called_once()

    def test_xlsx_extracts_cells_with_sheet_page_reference(self):
        raw = BytesIO()
        with zipfile.ZipFile(raw, "w") as archive:
            archive.writestr("xl/workbook.xml", '<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships"><sheets><sheet name="Clinical" sheetId="1" r:id="rId1"/></sheets></workbook>')
            archive.writestr("xl/_rels/workbook.xml.rels", '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships"><Relationship Id="rId1" Target="worksheets/sheet1.xml" Type="worksheet"/></Relationships>')
            archive.writestr("xl/worksheets/sheet1.xml", '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"><sheetData><row r="1"><c r="A1" t="inlineStr"><is><t>Diagnosis</t></is></c><c r="B1" t="inlineStr"><is><t>Sprain</t></is></c></row></sheetData></worksheet>')
        upload_id = uuid4()
        result = DocumentExtractorService().extract(
            upload_id=upload_id, filename="note.xlsx",
            content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            body=raw.getvalue(),
        )
        self.assertEqual(result.status, "success")
        self.assertIn("Diagnosis | Sprain", result.full_text)
        self.assertEqual(result.pages[0].source_reference, f"upload:{upload_id}#page:1")


if __name__ == "__main__":
    unittest.main()
