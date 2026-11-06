from __future__ import annotations

from io import BytesIO
from uuid import UUID

from pypdf import PdfReader
from pypdf.errors import PdfReadError

from app.services.ai.extraction_contracts import (
    DocumentExtractionResult,
    ExtractionStatus,
    PageExtraction,
)


class PdfExtractor:
    """Extracts text from PDF documents, one page at a time.

    Scanned PDFs (image-only pages) are not supported by this extractor.
    Pages that yield no extractable text are reported as empty-page warnings,
    leaving OCR as a clearly defined extension point.
    """

    def extract(self, *, upload_id: UUID, filename: str, body: bytes) -> DocumentExtractionResult:
        reader = self._read_pdf(body)
        if reader is None:
            return DocumentExtractionResult(
                upload_id=upload_id,
                filename=filename,
                content_type="application/pdf",
                status="corrupted",
                errors=["PDF could not be parsed: file may be corrupted or not a valid PDF"],
            )

        pages: list[PageExtraction] = []
        warnings: list[str] = []
        full_text_parts: list[str] = []
        empty_page_numbers: list[int] = []

        for index, page in enumerate(reader.pages, start=1):
            page_text = self._extract_page_text(page)
            source_reference = f"upload:{upload_id}#page:{index}"
            pages.append(
                PageExtraction(
                    page_number=index,
                    text=page_text,
                    source_reference=source_reference,
                )
            )
            if page_text:
                full_text_parts.append(page_text)
            else:
                empty_page_numbers.append(index)
                warnings.append(f"Page {index} contains no extractable text (may be scanned or image-only)")

        if not pages:
            return DocumentExtractionResult(
                upload_id=upload_id,
                filename=filename,
                content_type="application/pdf",
                status="empty",
                page_count=0,
                warnings=["PDF contains no pages"],
            )

        if empty_page_numbers:
            warnings.append(
                f"{len(empty_page_numbers)} page(s) contain no extractable text: "
                + ", ".join(str(n) for n in empty_page_numbers)
            )

        full_text = "\n\n--- Page Break ---\n\n".join(full_text_parts)
        status: ExtractionStatus = "empty" if not full_text_parts else "success"

        return DocumentExtractionResult(
            upload_id=upload_id,
            filename=filename,
            content_type="application/pdf",
            status=status,
            pages=pages,
            full_text=full_text,
            page_count=len(pages),
            warnings=warnings,
        )

    def _read_pdf(self, body: bytes) -> PdfReader | None:
        try:
            return PdfReader(BytesIO(body))
        except (PdfReadError, ValueError, TypeError):
            return None

    def _extract_page_text(self, page) -> str:
        try:
            text = page.extract_text() or ""
        except Exception:
            text = ""
        return text.strip()
