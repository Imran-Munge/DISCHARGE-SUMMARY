from __future__ import annotations

import zipfile
from io import BytesIO
from uuid import UUID

from docx import Document
from docx.opc.exceptions import PackageNotFoundError

from app.services.ai.extraction_contracts import (
    DocumentExtractionResult,
    ExtractionStatus,
    PageExtraction,
)


class DocxExtractor:
    """Extracts text from DOCX documents.

    DOCX is a flow-based format without fixed pages, so the entire document
    is reported as a single page (page 1). Paragraph-level granularity can be
    added later if needed.
    """

    def extract(self, *, upload_id: UUID, filename: str, body: bytes) -> DocumentExtractionResult:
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

        paragraphs = [p.text for p in document.paragraphs if p.text.strip()]
        full_text = "\n".join(paragraphs)

        pages: list[PageExtraction] = []
        warnings: list[str] = []

        if paragraphs:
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
