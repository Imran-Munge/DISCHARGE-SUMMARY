from __future__ import annotations

import posixpath
import zipfile
from io import BytesIO
from xml.etree import ElementTree as ET
from uuid import UUID

from app.core.config import settings
from app.services.ai.extraction_contracts import DocumentExtractionResult, PageExtraction


class XlsxExtractor:
    """Read worksheet cell values from XLSX without evaluating formulas."""

    CONTENT_TYPE = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
    NS = {"m": "http://schemas.openxmlformats.org/spreadsheetml/2006/main",
          "r": "http://schemas.openxmlformats.org/officeDocument/2006/relationships",
          "p": "http://schemas.openxmlformats.org/package/2006/relationships"}

    def extract(self, *, upload_id: UUID, filename: str, body: bytes) -> DocumentExtractionResult:
        base = dict(upload_id=upload_id, filename=filename, content_type=self.CONTENT_TYPE)
        try:
            with zipfile.ZipFile(BytesIO(body)) as archive:
                entries = archive.infolist()
                if len(entries) > settings.DOCX_MAX_ZIP_ENTRIES or sum(e.file_size for e in entries) > settings.DOCX_MAX_UNCOMPRESSED_BYTES:
                    return DocumentExtractionResult(**base, status="unsupported", errors=["XLSX archive exceeds safe extraction limits"])
                names = set(archive.namelist())
                if "xl/workbook.xml" not in names or "xl/_rels/workbook.xml.rels" not in names:
                    return DocumentExtractionResult(**base, status="corrupted", errors=["XLSX workbook structure is invalid"])
                workbook = ET.fromstring(archive.read("xl/workbook.xml"))
                relationships = ET.fromstring(archive.read("xl/_rels/workbook.xml.rels"))
                targets = {rel.attrib["Id"]: rel.attrib["Target"] for rel in relationships.findall("p:Relationship", self.NS)}
                shared: list[str] = []
                if "xl/sharedStrings.xml" in names:
                    shared_root = ET.fromstring(archive.read("xl/sharedStrings.xml"))
                    shared = ["".join(t.text or "" for t in item.findall(".//m:t", self.NS)) for item in shared_root.findall("m:si", self.NS)]
                pages: list[PageExtraction] = []
                full_text_parts: list[str] = []
                for page_number, sheet in enumerate(workbook.findall("m:sheets/m:sheet", self.NS), 1):
                    rid = sheet.attrib.get(f"{{{self.NS['r']}}}id")
                    target = targets.get(rid or "")
                    if not target:
                        continue
                    clean_target = target.lstrip("/")
                    path = posixpath.normpath(clean_target if clean_target.startswith("xl/") else posixpath.join("xl", clean_target))
                    if path not in names:
                        continue
                    root = ET.fromstring(archive.read(path))
                    lines: list[str] = []
                    for row in root.findall(".//m:sheetData/m:row", self.NS):
                        values: list[str] = []
                        for cell in row.findall("m:c", self.NS):
                            value = cell.find("m:v", self.NS)
                            text = value.text or "" if value is not None else ""
                            if cell.attrib.get("t") == "s" and text:
                                try:
                                    text = shared[int(text)]
                                except (ValueError, IndexError):
                                    text = ""
                            elif cell.attrib.get("t") == "inlineStr":
                                text = "".join(t.text or "" for t in cell.findall(".//m:t", self.NS))
                            values.append(text.strip())
                        if any(values):
                            lines.append(" | ".join(values))
                    sheet_text = f"Worksheet: {sheet.attrib.get('name', f'Sheet {page_number}')}\n" + "\n".join(lines)
                    pages.append(PageExtraction(page_number=page_number, text=sheet_text, source_reference=f"upload:{upload_id}#page:{page_number}", is_blank=not bool(lines)))
                    if lines:
                        full_text_parts.append(sheet_text)
        except (zipfile.BadZipFile, ET.ParseError, KeyError, OSError):
            return DocumentExtractionResult(**base, status="corrupted", errors=["XLSX workbook could not be parsed"])
        full_text = "\n\n".join(full_text_parts)
        status = "success" if full_text.strip() else "empty"
        return DocumentExtractionResult(**base, status=status, pages=pages, full_text=full_text, page_count=len(pages), errors=[] if full_text else ["XLSX workbook contains no extractable cell text"])
