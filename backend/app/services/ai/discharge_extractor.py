"""Discharge summary extraction service using deterministic Python mapper.

Extracts structured discharge summary data from PDF documents using
pyMuPDF text extraction and Tesseract OCR, mapping raw text to the
DischargeSummaryExtraction schema with proper evidence tracking.

Never invents values. If information is absent, keeps it missing and
flags it for doctor review. Deterministic - no external AI required.
"""

from __future__ import annotations

from typing import Optional
from uuid import UUID

from app.services.ai.extraction_schema import DischargeSummaryExtraction, PDFTemplateData
from app.services.ai.extraction_mapper import map_extraction_result, create_extraction_from_result
from app.services.ai.ocr_interface import OcrServiceInterface
from app.services.pdf_template import create_pdf_template


class DischargeSummaryExtractorService:
    """Service for extracting structured discharge summary data from documents.

    Uses deterministic Python extraction mapping pyMuPDF text and Tesseract
    OCR output to extract all fields matching the 3-page hospital template.

    Extraction preserves source evidence and page references. Missing,
    ambiguous, or conflicting fields are flagged for doctor review.
    """

    def __init__(
        self,
        ocr_service: Optional[OcrServiceInterface] = None,
    ) -> None:
        self._ocr_service = ocr_service

    def extract(
        self,
        *,
        upload_id: UUID,
        filename: str,
        pdf_bytes: bytes,
        document_page_texts: dict[int, str] | None = None,
    ) -> DischargeSummaryExtraction:
        """Extract discharge summary data from a PDF document.

        Uses deterministic Python mapper with pyMuPDF and Tesseract OCR.
        Never makes external API calls or requires Anthropic/OpenAI/Gemini.

        Args:
            upload_id: Upload identifier for tracking
            filename: Original filename
            pdf_bytes: Raw PDF bytes
            document_page_texts: Optional pre-extracted text per page

        Returns:
            Structured extraction matching the 3-page hospital template
            with evidence tracking and missing field warnings.
        """
        # Use the extraction result from the document extractor path,
        # then map it through the deterministic mapper.
        # If document_page_texts are provided, use those directly;
        # otherwise, create an extraction result from the PDF bytes.
        if document_page_texts is not None:
            # Build a minimal DocumentExtractionResult from provided page texts
            from app.services.ai.document_extractor import DocumentExtractorService
            from app.services.ai.extraction_contracts import DocumentExtractionResult, PageExtraction

            # Create pages from the provided texts
            pages = []
            full_text_parts = []
            for page_num, text in sorted(document_page_texts.items()):
                pages.append(
                    PageExtraction(
                        page_number=page_num,
                        text=text,
                        source_reference=f"upload:{upload_id}#page:{page_num}",
                        ocr_applied=False,
                    )
                )
                full_text_parts.append(text)

            full_text = "\n\n".join(full_text_parts) if full_text_parts else ""
            result = DocumentExtractionResult(
                upload_id=upload_id,
                filename=filename,
                content_type="application/pdf",
                status="success" if full_text else "empty",
                pages=pages,
                full_text=full_text,
                page_count=len(pages),
            )
        else:
            # Use the document extractor service to extract from PDF bytes
            document_extractor = DocumentExtractorService(ocr_service=self._ocr_service)
            result = document_extractor.extract(
                upload_id=upload_id,
                filename=filename,
                content_type="application/pdf",
                body=pdf_bytes,
            )

        # Map the extraction result through the deterministic Python mapper
        extraction = map_extraction_result(result)
        return extraction

    def extract_and_build_template(
        self,
        *,
        upload_id: UUID,
        filename: str,
        pdf_bytes: bytes,
        document_page_texts: dict[int, str] | None = None,
    ) -> PDFTemplateData:
        """Extract and convert directly to PDF template data.

        Args:
            upload_id: Upload identifier
            filename: Original filename
            pdf_bytes: Raw PDF bytes
            document_page_texts: Optional pre-extracted text per page

        Returns:
            PDFTemplateData ready for PDF generation
        """
        extraction = self.extract(
            upload_id=upload_id,
            filename=filename,
            pdf_bytes=pdf_bytes,
            document_page_texts=document_page_texts,
        )
        return PDFTemplateData.from_extraction(extraction)

    def generate_pdf(self, template_data: PDFTemplateData) -> bytes:
        """Generate the exact 3-page discharge summary PDF.

        Args:
            template_data: Validated template data

        Returns:
            PDF bytes
        """
        return create_pdf_template(template_data)

    def close(self) -> None:
        """Close underlying resources."""
        # No anthropic client to close; OCR service may have resources
        if self._ocr_service and hasattr(self._ocr_service, 'close'):
            self._ocr_service.close()


def create_discharge_extractor_service(
    ocr_service: Optional[OcrServiceInterface] = None,
) -> DischargeSummaryExtractorService:
    """Factory function to create a DischargeSummaryExtractorService.

    Creates a service that uses the deterministic Python extraction mapper.
    No Anthropic SDK or API key required.
    """
    return DischargeSummaryExtractorService(ocr_service=ocr_service)