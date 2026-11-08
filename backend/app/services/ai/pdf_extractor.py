from __future__ import annotations

from io import BytesIO
from typing import Optional
from uuid import UUID

from PIL import Image
from pypdf import PdfReader
from pypdf.errors import PdfReadError

from app.services.ai.extraction_contracts import (
    DocumentExtractionResult,
    ExtractionStatus,
    PageExtraction,
)
from app.services.ai.ocr_contracts import OcrResult, OcrWord
from app.services.ai.ocr_interface import OcrServiceInterface

# Resource limits for OCR processing
MAX_OCR_PAGES_PER_DOCUMENT = 50


class PdfExtractor:
    """Extracts text from PDF documents, one page at a time.

    Pages with selectable text are extracted natively. Pages with no
    extractable text (e.g. scanned or image-only pages) are routed to
    an optional OCR service. OCR is kept separate from native extraction.
    """

    def __init__(self, ocr_service: Optional[OcrServiceInterface] = None) -> None:
        self._ocr_service = ocr_service
        self._ocr_available = ocr_service is not None and ocr_service.is_available()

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
        ocr_page_numbers: list[int] = []
        ocr_error_pages: list[int] = []
        empty_page_numbers: list[int] = []
        ocr_page_count = 0

        for index, page in enumerate(reader.pages, start=1):
            page_text = self._extract_page_text(page)
            source_reference = f"upload:{upload_id}#page:{index}"

            if page_text:
                pages.append(
                    PageExtraction(
                        page_number=index,
                        text=page_text,
                        source_reference=source_reference,
                        ocr_applied=False,
                    )
                )
                full_text_parts.append(page_text)
            else:
                # No native text — attempt OCR if available and within limits
                ocr_result = self._ocr_page(index, body, upload_id, ocr_page_count)
                if ocr_result.skipped:
                    # OCR skipped due to resource limits
                    pages.append(
                        PageExtraction(
                            page_number=index,
                            text="",
                            source_reference=source_reference,
                            ocr_applied=False,
                        )
                    )
                    empty_page_numbers.append(index)
                    warnings.append(
                        f"Page {index} OCR skipped: page limit reached "
                        f"({MAX_OCR_PAGES_PER_DOCUMENT} pages max)"
                    )
                elif ocr_result.success:
                    # OCR was applied (even if text is empty)
                    ocr_page_count += 1
                    ocr_page_numbers.append(index)
                    pages.append(
                        PageExtraction(
                            page_number=index,
                            text=ocr_result.text,
                            source_reference=source_reference,
                            ocr_applied=True,
                            ocr_words=ocr_result.words,
                        )
                    )
                    if ocr_result.text:
                        full_text_parts.append(ocr_result.text)
                    if ocr_result.warnings:
                        warnings.extend(ocr_result.warnings)
                else:
                    pages.append(
                        PageExtraction(
                            page_number=index,
                            text="",
                            source_reference=source_reference,
                            ocr_applied=False,
                        )
                    )
                    empty_page_numbers.append(index)
                    if ocr_result.error:
                        ocr_error_pages.append(index)
                        warnings.append(f"Page {index} OCR failed: {ocr_result.error}")
                    else:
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

        if ocr_page_numbers:
            warnings.append(
                f"{len(ocr_page_numbers)} page(s) required OCR: "
                + ", ".join(str(n) for n in ocr_page_numbers)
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

    def _ocr_page(
        self,
        page_index: int,
        pdf_body: bytes,
        upload_id: UUID,
        ocr_page_count: int,
    ) -> OcrResult:
        """Render a single PDF page to an image and run OCR on it.

        Returns an OcrResult with an additional `skipped` attribute set to
        True when OCR is skipped due to resource limits.
        """
        if ocr_page_count >= MAX_OCR_PAGES_PER_DOCUMENT:
            return OcrResult(success=False, skipped=True, error="OCR page limit reached")

        if not self._ocr_available or self._ocr_service is None:
            return OcrResult(
                success=False,
                error="OCR service is not available",
            )

        try:
            from pdf2image import convert_from_bytes
        except ImportError:
            return OcrResult(
                success=False,
                error="pdf2image package is not installed",
            )

        try:
            images = convert_from_bytes(
                pdf_body,
                first_page=page_index,
                last_page=page_index,
                fmt="png",
                thread_count=1,
            )
        except Exception as exc:
            return OcrResult(
                success=False,
                error=f"PDF page rendering failed: {exc}",
            )

        if not images:
            return OcrResult(
                success=False,
                error="PDF page rendering returned no image",
            )

        image = images[0]

        # Apply resource limits
        max_dim = 2000
        width, height = image.size
        if width > max_dim or height > max_dim:
            scale = min(max_dim / width, max_dim / height)
            image = image.resize((int(width * scale), int(height * scale)), Image.Resampling.LANCZOS)

        buffer = BytesIO()
        image.save(buffer, format="PNG")
        image_bytes = buffer.getvalue()

        return self._ocr_service.ocr_image(image_bytes=image_bytes, image_format="PNG")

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
