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

    # Inline images / embedded media
    try:
        if document.inline_shapes:
            warnings.append(
                f"Document contains {len(document.inline_shapes)} inline image(s) "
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
