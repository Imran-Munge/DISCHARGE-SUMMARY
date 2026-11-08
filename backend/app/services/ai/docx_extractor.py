from __future__ import annotations

import zipfile
from io import BytesIO
from uuid import UUID

from app.core.config import settings
from docx import Document
from docx.oxml.ns import qn
from docx.opc.exceptions import PackageNotFoundError
from docx.table import Table
from docx.text.paragraph import Paragraph

from app.services.ai.extraction_contracts import (
    DocumentExtractionResult,
    ExtractionStatus,
    PageExtraction,
)


def _format_table(table: Table, table_index: int) -> str:
    """Render a DOCX table as a structured text block preserving row/column layout.

    Empty cells are preserved as empty strings between column separators so
    column alignment is maintained across rows.
    """
    rows = []
    for row in table.rows:
        cells = []
        for cell in row.cells:
            cell_text = cell.text.replace("\n", " ").strip()
            cells.append(cell_text)
        rows.append(" | ".join(cells))

    header = f"[TABLE {table_index}: rows={len(table.rows)}, cols={len(table.columns)}]"
    separator = " | ".join(["---"] * len(table.columns))
    lines = [header, separator] + rows
    lines.append(f"[END TABLE {table_index}]")
    return "\n".join(lines)


def _count_nested_tables(table: Table) -> int:
    """Count nested tables within a DOCX table (tables inside cells)."""
    count = 0
    try:
        for row in table.rows:
            for cell in row.cells:
                nested = cell.tables
                count += len(nested)
                for nt in nested:
                    count += _count_nested_tables(nt)
    except Exception:
        pass
    return count


def _count_merged_cells(table: Table) -> int:
    """Count merged cells in a DOCX table.

    Merged cells span multiple rows or columns. python-docx represents
    merged cells via w:gridSpan (horizontal merge) and w:vMerge
    (vertical merge) elements in the cell's tcPr. We inspect those
    elements directly rather than relying on row.cells length, which
    python-docx already resolves into individual cells.
    """
    merged_count = 0
    try:
        for row in table.rows:
            for cell in row.cells:
                tc_pr = cell._tc.tcPr
                if tc_pr is None:
                    continue
                # Check for horizontal merge (gridSpan)
                grid_span = tc_pr.find(qn("w:gridSpan"))
                if grid_span is not None:
                    try:
                        val = int(grid_span.get(qn("w:val"), "1"))
                        if val > 1:
                            merged_count += 1
                    except (ValueError, TypeError):
                        pass
                # Check for vertical merge (vMerge)
                v_merge = tc_pr.find(qn("w:vMerge"))
                if v_merge is not None:
                    val = v_merge.get(qn("w:val"))
                    # "continue" means this cell continues a vertical merge
                    # from the cell above; "restart" starts a new merge.
                    # Either way, this cell is part of a merged region.
                    if val in ("continue", "restart", None):
                        merged_count += 1
    except Exception:
        pass
    return merged_count


def _count_text_boxes(document: Document) -> int:
    """Count text boxes in a DOCX document.

    Text boxes are w:txbxContent elements. Each text box contains one
    w:txbxContent element. Count distinct text boxes by counting unique
    w:txbxContent elements in the document body.
    """
    count = 0
    try:
        body = document.element.body
        # Text boxes are w:txbxContent elements in the body
        text_boxes = body.findall(qn("w:txbxContent"))
        count = len(text_boxes)
    except Exception:
        pass
    return count


def _count_shapes(document: Document) -> int:
    """Count shape elements in a DOCX document.

    Counts w:drawing elements (which contain drawingML shapes). Does NOT
    count w:txbxContent elements — those are counted separately by
    _count_text_boxes to avoid double counting.
    """
    count = 0
    try:
        body = document.element.body
        drawings = body.findall(qn("w:drawing"))
        count = len(drawings)
    except Exception:
        pass
    return count


def _count_image_parts(document: Document) -> int:
    """Count image parts in a DOCX document via package relationships.

    Inspects document.part.related_parts for image content types
    (image/png, image/jpeg, image/gif, image/bmp, image/tiff, image/svg+xml).
    Also inspects headers and footers for images referenced via relationships.
    Avoids counting the same image part multiple times.
    """
    seen_part_names: set = set()
    count = 0
    try:
        # Check document part related_parts for image content types
        for part in document.part.related_parts.values():
            content_type = getattr(part, "content_type", "") or ""
            if content_type.startswith("image/") and part.partname not in seen_part_names:
                seen_part_names.add(part.partname)
                count += 1

        # Check headers and footers for images
        for section in document.sections:
            if section.header:
                for part in section.header.part.related_parts.values():
                    content_type = getattr(part, "content_type", "") or ""
                    if content_type.startswith("image/") and part.partname not in seen_part_names:
                        seen_part_names.add(part.partname)
                        count += 1
            if section.footer:
                for part in section.footer.part.related_parts.values():
                    content_type = getattr(part, "content_type", "") or ""
                    if content_type.startswith("image/") and part.partname not in seen_part_names:
                        seen_part_names.add(part.partname)
                        count += 1
    except Exception:
        pass
    return count


def _detect_unsupported_content(document: Document) -> list[str]:
    """Detect document content that cannot be reliably extracted.

    Returns a list of human-readable warning messages.
    """
    warnings: list[str] = []

    # Headers and footers
    try:
        for section in document.sections:
            header_texts = [p.text for p in section.header.paragraphs if p.text.strip()]
            if header_texts:
                warnings.append(
                    "Document contains header text that was not extracted "
                    "(headers are not reliably captured by this extractor)"
                )
                break
    except Exception:
        pass

    try:
        for section in document.sections:
            footer_texts = [p.text for p in section.footer.paragraphs if p.text.strip()]
            if footer_texts:
                warnings.append(
                    "Document contains footer text that was not extracted "
                    "(footers are not reliably captured by this extractor)"
                )
                break
    except Exception:
        pass

    # Images
    try:
        image_count = _count_image_parts(document)
        if image_count > 0:
            warnings.append(
                f"Document contains {image_count} image(s) "
                "that were not extracted (images are not processed by this extractor)"
            )
    except Exception:
        pass

    # Embedded objects / OLE parts
    try:
        related_parts = document.part.related_parts
        ole_parts = [
            p for p in related_parts.values()
            if "embedded" in str(p).lower() or "ole" in str(p).lower()
        ]
        if ole_parts:
            warnings.append(
                "Document contains embedded object(s) that were not extracted "
                "(embedded objects are not processed by this extractor)"
            )
    except Exception:
        pass

    # Text boxes and shapes
    try:
        text_box_count = _count_text_boxes(document)
        shape_count = _count_shapes(document)
        total_unsupported_shapes = text_box_count + shape_count
        if total_unsupported_shapes > 0:
            warnings.append(
                f"Document contains {total_unsupported_shapes} text box(es) or shape(s) "
                "that were not extracted (text boxes and drawing shapes are not "
                "processed by this extractor)"
            )
    except Exception:
        pass

    # Nested tables
    try:
        for table in document.tables:
            nested_count = _count_nested_tables(table)
            if nested_count > 0:
                warnings.append(
                    f"Document contains {nested_count} nested table(s) within tables "
                    "that were not fully extracted (nested table structure is not "
                    "preserved by this extractor)"
                )
                break
    except Exception:
        pass

    # Merged cells
    try:
        for table in document.tables:
            merged_count = _count_merged_cells(table)
            if merged_count > 0:
                warnings.append(
                    f"Document contains {merged_count} merged cell(s) within tables "
                    "that may cause column misalignment in extracted output"
                )
                break
    except Exception:
        pass

    return warnings


class DocxExtractor:
    """Extracts text from DOCX documents.

    DOCX is a flow-based format without fixed pages, so the entire document
    is reported as a single page (page 1). Paragraphs are extracted in order,
    followed by tables with row and column structure preserved.

    Tables are rendered as pipe-separated text blocks with empty cells
    preserved to maintain column alignment.
    """

    def extract(self, *, upload_id: UUID, filename: str, body: bytes) -> DocumentExtractionResult:
        # Validate ZIP archive structure BEFORE expanding with python-docx.
        # This prevents decompression bombs and excessive memory allocation.
        archive_error = self._validate_zip_archive(body)
        if archive_error is not None:
            return DocumentExtractionResult(
                upload_id=upload_id,
                filename=filename,
                content_type=(
                    "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
                ),
                status="corrupted",
                errors=[archive_error],
            )

        document = self._read_docx(body)
        if document is None:
            return DocumentExtractionResult(
                upload_id=upload_id,
                filename=filename,
                content_type=(
                    "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
                ),
                status="corrupted",
                errors=["DOCX could not be parsed: file may be corrupted or not a valid DOCX"],
            )

        # Iterate body children in document order to preserve paragraph/table sequence
        parts: list[str] = []
        warnings: list[str] = _detect_unsupported_content(document)
        table_count = 0

        try:
            body_element = document.element.body
            for child in body_element.iterchildren():
                tag = child.tag
                if tag == qn("w:p"):
                    para = Paragraph(child, document)
                    para_text = (para.text or "").strip()
                    if para_text:
                        parts.append(para_text)
                elif tag == qn("w:tbl"):
                    table_count += 1
                    table = Table(child, document)
                    table_text = _format_table(table, table_count)
                    parts.append(table_text)
        except Exception:
            # Fall back to simple paragraph extraction if ordered iteration fails
            parts = [p.text for p in document.paragraphs if p.text.strip()]

        full_text = "\n\n".join(parts)

        pages: list[PageExtraction] = []

        if full_text.strip():
            pages.append(
                PageExtraction(
                    page_number=1,
                    text=full_text,
                    source_reference=f"upload:{upload_id}#page:1",
                )
            )
        else:
            warnings.append("DOCX contains no extractable text")

        status: ExtractionStatus = "empty" if not full_text.strip() else "success"

        return DocumentExtractionResult(
            upload_id=upload_id,
            filename=filename,
            content_type=(
                "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
            ),
            status=status,
            pages=pages,
            full_text=full_text,
            page_count=len(pages),
            warnings=warnings,
        )

    def _read_docx(self, body: bytes) -> Document | None:
        try:
            return Document(BytesIO(body))
        except (PackageNotFoundError, zipfile.BadZipFile, ValueError, TypeError):
            return None

    def _validate_zip_archive(self, body: bytes) -> str | None:
        """Validate DOCX ZIP archive metadata before expansion.

        Checks:
        - Total uncompressed size (decompression bomb protection)
        - Individual ZIP entry size (single-entry bomb protection)
        - Number of ZIP entries (excessive entry count)
        - Compression ratio (suspiciously high ratio indicates a zip bomb)

        Returns an error message string if any limit is exceeded, or None
        if the archive passes all checks.
        """
        try:
            with zipfile.ZipFile(BytesIO(body)) as archive:
                entries = archive.infolist()

                # Entry count check
                max_entries = settings.DOCX_MAX_ZIP_ENTRIES
                if len(entries) > max_entries:
                    return (
                        f"DOCX archive has {len(entries)} entries, exceeding the limit of "
                        f"{max_entries} entries"
                    )

                # Total uncompressed size check
                max_uncompressed = settings.DOCX_MAX_UNCOMPRESSED_BYTES
                total_uncompressed = sum(item.file_size for item in entries)
                if total_uncompressed > max_uncompressed:
                    return (
                        f"DOCX archive uncompressed size ({total_uncompressed} bytes) exceeds "
                        f"the limit of {max_uncompressed} bytes"
                    )

                # Per-entry size check
                max_entry = settings.DOCX_MAX_ENTRY_BYTES
                for item in entries:
                    if item.file_size > max_entry:
                        return (
                            f"DOCX archive entry '{item.filename}' is {item.file_size} bytes, "
                            f"exceeding the per-entry limit of {max_entry} bytes"
                        )

                # Compression ratio check (compressed size vs uncompressed size)
                max_ratio = settings.DOCX_MAX_COMPRESSION_RATIO
                compressed_size = len(body)
                if compressed_size > 0 and total_uncompressed > 0:
                    ratio = total_uncompressed / compressed_size
                    if ratio > max_ratio:
                        return (
                            f"DOCX archive compression ratio ({ratio:.1f}:1) exceeds the "
                            f"limit of {max_ratio}:1, indicating a possible zip bomb"
                        )

        except zipfile.BadZipFile:
            return "DOCX archive is not a valid ZIP file"

        return None
