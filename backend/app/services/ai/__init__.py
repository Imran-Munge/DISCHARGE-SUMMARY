"""Provider-agnostic, safety-oriented AI discharge-summary foundation."""
from app.services.ai.contracts import EncounterContext, GenerationResult, SourceArtifact, StructuredDischargeDraft
from app.services.ai.document_extractor import DocumentExtractorInterface, DocumentExtractorService
from app.services.ai.extraction_contracts import DocumentExtractionResult, ExtractionStatus, PageExtraction
from app.services.ai.docx_extractor import DocxExtractor
from app.services.ai.pdf_extractor import PdfExtractor
from app.services.ai.providers import AudioTranscriptionProvider, DischargeSummaryProvider, MockDischargeSummaryProvider

__all__ = [
    "EncounterContext",
    "GenerationResult",
    "SourceArtifact",
    "StructuredDischargeDraft",
    "AudioTranscriptionProvider",
    "DischargeSummaryProvider",
    "MockDischargeSummaryProvider",
    "DocumentExtractionResult",
    "ExtractionStatus",
    "PageExtraction",
    "DocumentExtractorInterface",
    "DocumentExtractorService",
    "PdfExtractor",
    "DocxExtractor",
]
