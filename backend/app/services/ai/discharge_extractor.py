"""Discharge summary extraction service using Anthropic Claude Sonnet.

This service replaces the multi-stage normalization + generation pipeline
with a single, direct document-to-discharge-summary extraction using
Anthropic's document/image input capabilities.
"""

from __future__ import annotations

from typing import Optional
from uuid import UUID

from app.services.ai.anthropic_extractor import AnthropicExtractor, create_anthropic_extractor
from app.services.ai.extraction_schema import DischargeSummaryExtraction, PDFTemplateData
from app.services.ai.ocr_interface import OcrServiceInterface
from app.services.pdf_template import create_pdf_template


class DischargeSummaryExtractorService:
    """Service for extracting structured discharge summary data from documents.

    Uses Anthropic Claude Sonnet directly with document/image input
    to extract all fields matching the 3-page hospital template.
    """

    def __init__(
        self,
        extractor: Optional[AnthropicExtractor] = None,
        ocr_service: Optional[OcrServiceInterface] = None,
    ) -> None:
        self._extractor = extractor or create_anthropic_extractor(ocr_service=ocr_service)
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

        Args:
            upload_id: Upload identifier for tracking
            filename: Original filename
            pdf_bytes: Raw PDF bytes
            document_page_texts: Optional pre-extracted text per page

        Returns:
            Structured extraction matching the 3-page hospital template
        """
        return self._extractor.extract_from_pdf(
            upload_id=upload_id,
            filename=filename,
            pdf_bytes=pdf_bytes,
            document_page_texts=document_page_texts,
        )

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
        self._extractor.close()


def create_discharge_extractor_service(
    ocr_service: Optional[OcrServiceInterface] = None,
) -> DischargeSummaryExtractorService:
    """Factory function to create a DischargeSummaryExtractorService."""
    return DischargeSummaryExtractorService(ocr_service=ocr_service)