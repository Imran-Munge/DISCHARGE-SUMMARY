from __future__ import annotations

import time
from concurrent.futures import ThreadPoolExecutor, TimeoutError as FutureTimeoutError
from io import BytesIO
from typing import Optional
from uuid import UUID

from PIL import Image
from pypdf import PdfReader
from pypdf.errors import PdfReadError

from app.core.config import settings
from app.services.ai.extraction_contracts import (
    DocumentExtractionResult,
    ExtractionStatus,
    NativeTextSpan,
    PageExtraction,
)
from app.services.ai.ocr_contracts import OcrResult, OcrWord
from app.services.ai.ocr_interface import OcrServiceInterface

# Resource limits for OCR processing (page-level cap, kept for backward compatibility)
MAX_OCR_PAGES_PER_DOCUMENT = 50


class PdfExtractor:
    """Extracts text from PDF documents, one page at a time.

    Pages with selectable text are extracted natively. Pages with no
    extractable text (e.g. scanned or image-only pages) are routed to
    an optional OCR service. OCR is kept separate from native extraction.

    Safety limits enforced:
    - Encrypted/password-protected PDFs are rejected as "unsupported" (not "corrupted").
    - Maximum pages per document (MAX_PDF_PAGES_PER_DOCUMENT).
    - Total extraction deadline covering native + OCR (MAX_PDF_EXTRACTION_SECONDS).
    """

    def __init__(self, ocr_service: Optional[OcrServiceInterface] = None) -> None:
        self._ocr_service = ocr_service
        self._ocr_available = ocr_service is not None and ocr_service.is_available()

    def extract(self, *, upload_id: UUID, filename: str, body: bytes) -> DocumentExtractionResult:
        start_time = time.monotonic()

        # Read settings at extraction time (allows test overrides to take effect)
        self._max_pages = settings.MAX_PDF_PAGES_PER_DOCUMENT
        self._max_seconds = settings.MAX_PDF_EXTRACTION_SECONDS
        self._ocr_page_timeout = settings.OCR_PAGE_TIMEOUT_SECONDS
        self._pdf_render_timeout = settings.PDF_RENDER_TIMEOUT_SECONDS
        self._ocr_languages = settings.OCR_LANGUAGES

        reader = self._read_pdf(body)
        if reader is None:
            return DocumentExtractionResult(
                upload_id=upload_id,
                filename=filename,
                content_type="application/pdf",
                status="corrupted",
                errors=["PDF could not be parsed: file may be corrupted or not a valid PDF"],
            )

        # Detect encrypted/password-protected PDFs before touching pages.
        # We never attempt to bypass passwords.
        if getattr(reader, "is_encrypted", False):
            return DocumentExtractionResult(
                upload_id=upload_id,
                filename=filename,
                content_type="application/pdf",
                status="unsupported",
                errors=[
                    "PDF is password-protected or encrypted and cannot be extracted without a password"
                ],
                warnings=[
                    "Encrypted PDFs are not processed; provide an unencrypted copy for extraction"
                ],
            )

        # Enforce page count limit before processing any pages.
        total_pages = len(reader.pages)
        if total_pages > self._max_pages:
            return DocumentExtractionResult(
                upload_id=upload_id,
                filename=filename,
                content_type="application/pdf",
                status="unsupported",
                errors=[
                    f"PDF has {total_pages} pages, exceeding the limit of {self._max_pages} pages per document"
                ],
                warnings=[
                    "Large PDFs are rejected to bound memory and processing time"
                ],
            )

        pages: list[PageExtraction] = []
        warnings: list[str] = []
        full_text_parts: list[str] = []
        ocr_page_numbers: list[int] = []
        ocr_error_pages: list[int] = []
        empty_page_numbers: list[int] = []
        blank_page_numbers: list[int] = []
        image_only_page_numbers: list[int] = []
        annotation_count = 0
        ocr_page_count = 0
        deadline_exceeded = False
        pages_skipped_due_to_limit = 0

        for index, page in enumerate(reader.pages, start=1):
            # Enforce total extraction deadline (native + OCR).
            elapsed = time.monotonic() - start_time
            if elapsed > self._max_seconds:
                deadline_exceeded = True
                pages_skipped_due_to_limit = total_pages - index + 1
                warnings.append(
                    f"Extraction deadline reached ({self._max_seconds}s). "
                    f"Stopped at page {index}; {pages_skipped_due_to_limit} page(s) not processed."
                )
                break

            # Enforce per-page OCR time budget: if remaining time is less than
            # the per-page OCR timeout, skip OCR for remaining pages and report
            # a timeout rather than starting an OCR operation that cannot
            # complete within the budget.
            remaining = self._max_seconds - elapsed
            if remaining <= 0:
                deadline_exceeded = True
                pages_skipped_due_to_limit = total_pages - index + 1
                warnings.append(
                    f"Extraction deadline reached ({self._max_seconds}s). "
                    f"Stopped at page {index}; {pages_skipped_due_to_limit} page(s) not processed."
                )
                break

            page_text, native_text_spans = self._extract_page_text_with_spans(page)
            source_reference = f"upload:{upload_id}#page:{index}"

            # Detect annotations/form fields on this page
            page_annotation_count = 0
            try:
                annots = page.get("/Annots")
                if annots is not None:
                    # pypdf may return a single DictionaryObject or an ArrayObject
                    if hasattr(annots, "__len__"):
                        page_annotation_count = len(annots)
                    else:
                        page_annotation_count = 1
                    annotation_count += page_annotation_count
            except Exception:
                pass

            if page_text:
                page_extraction = PageExtraction(
                    page_number=index,
                    text=page_text,
                    source_reference=source_reference,
                    ocr_applied=False,
                )
                page_extraction._native_text_spans = native_text_spans
                pages.append(page_extraction)
                full_text_parts.append(page_text)
            else:
                # No native text — attempt OCR if available and within limits
                # Check if there's enough time budget for at least one OCR page
                if remaining < self._ocr_page_timeout:
                    deadline_exceeded = True
                    pages_skipped_due_to_limit = total_pages - index + 1
                    warnings.append(
                        f"Insufficient time budget for OCR on page {index} "
                        f"(remaining {remaining:.1f}s, need {self._ocr_page_timeout}s). "
                        f"{pages_skipped_due_to_limit} page(s) not processed."
                    )
                    break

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
                    is_blank_page = not ocr_result.text.strip()
                    pages.append(
                        PageExtraction(
                            page_number=index,
                            text=ocr_result.text,
                            source_reference=source_reference,
                            ocr_applied=True,
                            ocr_words=ocr_result.words,
                            is_image_only=True,
                            is_blank=is_blank_page,
                        )
                    )
                    if ocr_result.text:
                        full_text_parts.append(ocr_result.text)
                    if ocr_result.warnings:
                        warnings.extend(ocr_result.warnings)
                else:
                    # OCR was attempted but failed
                    pages.append(
                        PageExtraction(
                            page_number=index,
                            text="",
                            source_reference=source_reference,
                            ocr_applied=False,
                            is_blank=False,
                            is_ocr_failed=True,
                        )
                    )
                    empty_page_numbers.append(index)
                    if ocr_result.error:
                        ocr_error_pages.append(index)
                        if "timeout" in ocr_result.error.lower():
                            warnings.append(f"Page {index} OCR timed out: {ocr_result.error}")
                        elif "OCR service is not available" in ocr_result.error:
                            pages[-1].is_blank = True
                            pages[-1].is_ocr_failed = False
                            blank_page_numbers.append(index)
                            warnings.append(
                                f"Page {index} OCR service is not available. "
                                "Install tesseract-ocr on the backend to process scanned PDFs."
                            )
                        else:
                            warnings.append(f"Page {index} OCR failed: {ocr_result.error}")
                    else:
                        warnings.append(f"Page {index} contains no extractable text (may be scanned or image-only)")
                        blank_page_numbers.append(index)

        if not pages:
            if deadline_exceeded:
                return DocumentExtractionResult(
                    upload_id=upload_id,
                    filename=filename,
                    content_type="application/pdf",
                    status="timeout",
                    page_count=0,
                    warnings=[
                        f"Extraction deadline reached ({self._max_seconds}s). "
                        "No pages could be processed before the deadline."
                    ],
                )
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

        if blank_page_numbers:
            warnings.append(
                f"{len(blank_page_numbers)} page(s) appear blank: "
                + ", ".join(str(n) for n in blank_page_numbers)
            )

        if image_only_page_numbers:
            warnings.append(
                f"{len(image_only_page_numbers)} page(s) contain image-only content: "
                + ", ".join(str(n) for n in image_only_page_numbers)
            )

        if ocr_page_numbers:
            warnings.append(
                f"{len(ocr_page_numbers)} page(s) required OCR: "
                + ", ".join(str(n) for n in ocr_page_numbers)
            )

        if annotation_count > 0:
            warnings.append(
                f"{annotation_count} PDF annotation/form field(s) detected across pages "
                "(annotations are not extracted as text)"
            )

        if deadline_exceeded:
            warnings.append(
                f"Total extraction time exceeded {self._max_seconds}s; "
                f"processing stopped early."
            )

        full_text = "\n\n--- Page Break ---\n\n".join(full_text_parts)
        # Determine status: timeout if deadline was exceeded and we have some
        # pages but not all; otherwise success if we have any text.
        if deadline_exceeded and not full_text_parts:
            status: ExtractionStatus = "timeout"
        elif deadline_exceeded:
            # Partial success: some pages extracted before deadline
            status = "success"
        else:
            status = "empty" if not full_text_parts else "success"

        return DocumentExtractionResult(
            upload_id=upload_id,
            filename=filename,
            content_type="application/pdf",
            status=status,
            pages=pages,
            full_text=full_text,
            page_count=len(pages),
            warnings=warnings,
            annotation_count=annotation_count,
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
            # Render PDF page to image with a cooperative timeout.
            # pdf2image calls pdftoppm as a subprocess; we cannot kill it from
            # outside, but ThreadPoolExecutor + future.result(timeout=...) lets
            # us stop waiting after the configured deadline. The subprocess may
            # continue running in the background (cooperative timeout).
            with ThreadPoolExecutor(max_workers=1) as executor:
                future = executor.submit(
                    convert_from_bytes,
                    pdf_body,
                    first_page=page_index,
                    last_page=page_index,
                    fmt="png",
                    thread_count=1,
                )
                images = future.result(timeout=self._pdf_render_timeout)
        except FutureTimeoutError:
            return OcrResult(
                success=False,
                error=f"PDF page rendering timed out after {self._pdf_render_timeout}s",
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

        try:
            return self._ocr_service.ocr_image(
                image_bytes=image_bytes,
                image_format="PNG",
                languages=self._ocr_languages,
            )
        except TypeError as exc:
            if "languages" in str(exc):
                # OCR service doesn't accept languages parameter; retry without it
                return self._ocr_service.ocr_image(
                    image_bytes=image_bytes,
                    image_format="PNG",
                )
            raise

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

    def _extract_page_text_with_spans(self, page) -> tuple[str, list[NativeTextSpan]]:
        spans: list[NativeTextSpan] = []

        def capture_text(text, current_matrix, text_matrix, _font, _font_size) -> None:
            if not isinstance(text, str) or not text.strip():
                return
            try:
                x = float(
                    text_matrix[4] * current_matrix[0]
                    + text_matrix[5] * current_matrix[2]
                    + current_matrix[4]
                )
                y = float(
                    text_matrix[4] * current_matrix[1]
                    + text_matrix[5] * current_matrix[3]
                    + current_matrix[5]
                )
            except (IndexError, OverflowError, TypeError, ValueError):
                return
            spans.append(NativeTextSpan(text=text, x=x, y=y))

        try:
            text = page.extract_text(visitor_text=capture_text) or ""
        except TypeError:
            return self._extract_page_text(page), []
        except Exception:
            return self._extract_page_text(page), []
        return text.strip(), spans
