"""Provider-agnostic, safety-oriented AI discharge-summary foundation."""
from app.services.ai.contracts import EncounterContext, GenerationResult, SourceArtifact, StructuredDischargeDraft
from app.services.ai.document_extractor import DocumentExtractorInterface, DocumentExtractorService
from app.services.ai.extraction_contracts import DocumentExtractionResult, ExtractionStatus, PageExtraction
from app.services.ai.docx_extractor import DocxExtractor
from app.services.ai.generation_service import GenerationService, GenerationServiceInterface
from app.services.ai.mock_transcription_provider import MockTranscriptionProvider
from app.services.ai.ocr_contracts import OcrResult
from app.services.ai.ocr_interface import OcrServiceInterface
from app.services.ai.normalization_contracts import (
    Allergy,
    Diagnosis,
    EncounterDates,
    ExaminationFinding,
    FindingStatus,
    FollowUpInstruction,
    HistoryEntry,
    Investigation,
    Medication,
    NormalizationResult,
    NormalizedClinicalData,
    NormalizedValue,
    NormalizationStatus,
    PatientDemographics,
    Procedure,
    SourceReference,
    Symptom,
)
from app.services.ai.normalization_service import NormalizationServiceInterface, MockNormalizationService
from app.services.ai.pipeline import PipelineOrchestrator, PipelineResult
from app.services.ai.pdf_extractor import PdfExtractor
from app.services.ai.providers import AudioTranscriptionProvider, DischargeSummaryProvider, MockDischargeSummaryProvider
from app.services.ai.transcription_contracts import (
    ProviderTranscriptionResult,
    TranscriptionResult,
    TranscriptionSegment,
)
from app.services.ai.transcription_service import TranscriptionService, TranscriptionServiceInterface
from app.services.ai.tesseract_ocr import TesseractOcrService
from app.services.ai.validation_contracts import ValidationIssue, ValidationResult, ValidationSeverity
from app.services.ai.validation_service import ValidationService, ValidationServiceInterface

__all__ = [
    "EncounterContext",
    "GenerationResult",
    "SourceArtifact",
    "StructuredDischargeDraft",
    "AudioTranscriptionProvider",
    "DischargeSummaryProvider",
    "MockDischargeSummaryProvider",
    "MockTranscriptionProvider",
    "MockNormalizationService",
    "DocumentExtractionResult",
    "ExtractionStatus",
    "PageExtraction",
    "DocumentExtractorInterface",
    "DocumentExtractorService",
    "PdfExtractor",
    "DocxExtractor",
    "OcrResult",
    "OcrServiceInterface",
    "TesseractOcrService",
    "ProviderTranscriptionResult",
    "TranscriptionResult",
    "TranscriptionSegment",
    "TranscriptionService",
    "TranscriptionServiceInterface",
    "Allergy",
    "Diagnosis",
    "EncounterDates",
    "ExaminationFinding",
    "FindingStatus",
    "FollowUpInstruction",
    "HistoryEntry",
    "Investigation",
    "Medication",
    "NormalizationResult",
    "NormalizedClinicalData",
    "NormalizedValue",
    "NormalizationStatus",
    "PatientDemographics",
    "Procedure",
    "SourceReference",
    "Symptom",
    "NormalizationServiceInterface",
    "GenerationService",
    "GenerationServiceInterface",
    "PipelineOrchestrator",
    "PipelineResult",
    "ValidationIssue",
    "ValidationResult",
    "ValidationSeverity",
    "ValidationService",
    "ValidationServiceInterface",
]
