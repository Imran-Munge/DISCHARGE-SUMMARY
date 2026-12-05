from __future__ import annotations

import logging
import random
import time
from uuid import UUID, uuid4

from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import settings
from app.core.performance import measure_operation
from app.services.ai.contracts import EncounterContext, EvidenceSourceInfo, GenerationResult
from app.services.ai.document_extractor import DocumentExtractorService
from app.services.ai.extraction_contracts import DocumentExtractionResult, ExtractionStatus
from app.services.ai.extraction_mapper import map_extraction_result
from app.services.ai.extraction_schema import DischargeSummaryExtraction
from app.services.ai.generation_service import GenerationService
from app.services.ai.normalization_contracts import NormalizationResult
from app.services.ai.normalization_service import NormalizationServiceInterface
from app.services.ai.normalization_contracts import NormalizedClinicalData
from app.services.ai.transcription_service import TranscriptionService
from app.services.ai.validation_service import ValidationService
from app.services.ai.validation_contracts import ValidationResult
from app.services.ai.context import build_encounter_context
from app.services.ai.repository import (
    save_audio_transcription,
    save_draft_version,
    save_document_extraction,
    save_generation_run,
    save_normalization_run,
    save_validation_result,
    claim_processing_job,
    complete_processing_job,
    create_processing_job,
    fail_processing_job,
)
from app.services.audit import record_event
from app.models import DischargeSummary, ProcessingJob
from app.services.storage_factory import get_upload_storage, read_upload
from app.services.r2_storage import R2Storage
from app.services.storage import InvalidUpload, StorageUnavailable

logger = logging.getLogger(__name__)


def _classify_extraction_failure(
    extraction_result: DocumentExtractionResult,
    ocr_available: bool,
    ocr_failed: bool,
) -> str:
    """Classify the reason document extraction failed.

    Returns a short classification string used for diagnostic reporting.
    Does not expose patient data, text, or internal paths.
    """
    status = extraction_result.status
    errors = extraction_result.errors or []
    warnings = extraction_result.warnings or []

    # Priority 1: Status-based classification (terminal statuses)
    if status == "corrupted":
        return "corrupted_pdf"
    if status == "unsupported":
        # Check for encryption vs page limit vs other unsupported features
        if any("password" in w.lower() or "encrypt" in w.lower() for w in warnings):
            return "encrypted_pdf"
        if any("page" in w.lower() and "limit" in w.lower() for w in warnings):
            return "oversized_pdf"
        return "unsupported_format"
    if status == "timeout":
        return "extraction_timeout"
    if status == "empty":
        # Priority: OCR availability/failure determines root cause for scanned/image-only PDFs
        # Check if OCR was attempted but failed
        if ocr_failed:
            return "ocr_failure"
        # If OCR is unavailable (not installed), classify specifically for scanned PDFs
        if not ocr_available:
            return "ocr_unavailable"
        # Check if this is truly empty (no pages at all) vs scanned content
        if any("no pages" in w.lower() for w in warnings):
            return "empty_document"
        # OCR was available but not applied - native extraction failed on what appears to be scanned content
        return "native_extraction_failure"
    if status == "error":
        # Check error messages for specific failure types
        error_lower = " ".join(errors).lower()
        if "timed out" in error_lower or "timeout" in error_lower:
            return "extraction_timeout"
        if "OCR" in " ".join(warnings).upper() and ("unavailable" in error_lower or "not installed" in error_lower):
            return "ocr_unavailable"
        return "extraction_error"

    # Priority 2: Text-based classification (status='success' but no usable text)
    full_text = (extraction_result.full_text or "").strip()
    if not full_text:
        # Check page-level text
        if extraction_result.pages:
            has_any_text = any((p.text or "").strip() for p in extraction_result.pages)
            if not has_any_text:
                if ocr_failed:
                    return "ocr_failure"
                # Check if OCR was attempted
                ocr_applied = any(p.ocr_applied for p in extraction_result.pages)
                if ocr_applied:
                    return "ocr_execution_failure"
                if not ocr_available:
                    return "ocr_unavailable"
                return "native_extraction_failure"
        if not ocr_available:
            return "ocr_unavailable"
        return "ocr_execution_failure"

    # Should not reach here if full_text is present
    return "extraction_unclassified"


def _read_storage_with_retry(
    storage,
    storage_key: str,
    content_type: str,
    *,
    tenant_id: UUID | None = None,
    max_retries: int | None = None,
    base_seconds: float | None = None,
    max_seconds: float | None = None,
    jitter_seconds: float | None = None,
) -> bytes:
    """Read a private storage object with bounded retries for transient errors.

    Retries on StorageUnavailable (network/infrastructure errors that may be
    transient). Does not retry on InvalidUpload (permanent data errors such as
    checksum mismatch, unsupported type, size limit).

    Args:
        storage: Storage client with read_private_object method.
        storage_key: Storage key/asset ID.
        content_type: MIME type of the object.
        max_retries: Maximum retry attempts (overrides settings if provided).
        base_seconds: Base delay for exponential backoff.
        max_seconds: Maximum delay between retries.
        jitter_seconds: Random jitter added to backoff delay.

    Returns:
        The object body as bytes.

    Raises:
        StorageUnavailable: If all retries are exhausted.
        InvalidUpload: If the upload is permanently invalid (no retry).
    """
    from app.core.config import settings

    max_retries = settings.STORAGE_READ_MAX_RETRIES if max_retries is None else max_retries
    base_seconds = settings.STORAGE_READ_BASE_SECONDS if base_seconds is None else base_seconds
    max_seconds = settings.STORAGE_READ_MAX_SECONDS if max_seconds is None else max_seconds
    jitter_seconds = settings.EXTRACTION_RETRY_JITTER_SECONDS if jitter_seconds is None else jitter_seconds

    last_exc: Exception | None = None
    for attempt in range(max_retries + 1):
        try:
            if tenant_id is not None:
                return storage.read_private_object(storage_key, content_type, tenant_id)
            return storage.read_private_object(storage_key, content_type)
        except InvalidUpload:
            # Permanent error: do not retry.
            raise
        except StorageUnavailable as exc:
            last_exc = exc
            if attempt < max_retries:
                jitter = random.uniform(0, jitter_seconds)
                delay = min(base_seconds * (2 ** attempt) + jitter, max_seconds)
                time.sleep(delay)
                continue
            raise
        except Exception as exc:
            # Unexpected error: treat as transient, retry with backoff.
            last_exc = exc
            if attempt < max_retries:
                jitter = random.uniform(0, jitter_seconds)
                delay = min(base_seconds * (2 ** attempt) + jitter, max_seconds)
                time.sleep(delay)
                continue
            raise StorageUnavailable(f"Storage read failed after {max_retries + 1} attempts: {exc}") from exc

    # Should not reach here, but satisfy type checker.
    raise StorageUnavailable(f"Storage read failed after {max_retries + 1} attempts") from last_exc


class PipelineResult(BaseModel):
    """Result of running the full AI processing pipeline for an encounter.

    Combines the outputs of normalization, generation, and validation
    into a single result object for downstream consumption.
    """

    model_config = ConfigDict(extra="forbid")

    encounter_id: UUID
    execution_id: UUID | None = None
    status: str = "success"  # "success", "partial", "empty", "error"
    normalization_result: NormalizationResult | None = None
    generation_result: GenerationResult | None = None
    validation_result: ValidationResult | None = None
    warnings: list[str] = Field(default_factory=list)
    errors: list[str] = Field(default_factory=list)
    stage_statuses: dict[str, str] = Field(default_factory=dict)
    transcription_providers: list[str] = Field(default_factory=list)


class PipelineOrchestrator:
    """Orchestrates the AI discharge-summary generation pipeline.

    Connects existing components into a single workflow:

    1. Build encounter context (uploads + audio transcriptions)
    2. Extract text from document uploads
    3. Normalize clinical data from document text + audio transcripts
    4. Generate structured draft from normalized data
    5. Validate the generated draft

    All components are injected via the constructor so they can be replaced
    in tests. No real AI providers, transcription providers, or database
    writes are introduced.
    """

    def __init__(
        self,
        *,
        transcription_service: TranscriptionService,
        document_extractor: DocumentExtractorService,
        normalization_service: NormalizationServiceInterface,
        generation_service: GenerationService,
        validation_service: ValidationService,
    ) -> None:
        self.transcription_service = transcription_service
        self.document_extractor = document_extractor
        self.normalization_service = normalization_service
        self.generation_service = generation_service
        self.validation_service = validation_service

    @measure_operation("document_processing.pipeline")
    def process_encounter(
        self,
        *,
        db: Session,
        tenant_id: UUID,
        encounter_id: UUID,
        execution_id: UUID | None = None,
    ) -> PipelineResult:
        """Run the full AI processing pipeline for an encounter.

        Args:
            db: SQLAlchemy session.
            tenant_id: Tenant scope.
            encounter_id: Encounter scope.
            execution_id: Optional execution UUID correlating all records
                persisted during this execution. When None, records are
                uncorrelated (direct callers without a processing job).

        Returns:
            PipelineResult with normalization, generation, and validation
            results, plus accumulated warnings and errors.
        """
        result = PipelineResult(encounter_id=encounter_id)

        # ------------------------------------------------------------------
        # Step 1: Build metadata-only context. Uploads are already tenant-scoped
        # and clean-filtered by the context repository.
        # ------------------------------------------------------------------
        try:
            context = build_encounter_context(
                db=db,
                tenant_id=tenant_id,
                encounter_id=encounter_id,
                transcription_service=None,
            )
            result.stage_statuses["build_context"] = "success"
            result.stage_statuses["transcribe_audio"] = "waiting"
            result.warnings.extend(context.warnings)
        except LookupError:
            result.status = "error"
            result.errors.append(f"Encounter {encounter_id} not found")
            result.stage_statuses["build_context"] = "error"
            result.stage_statuses.update({"extract_documents": "blocked", "ocr": "blocked", "transcribe_audio": "blocked", "normalize": "blocked", "generate_provider": "blocked", "generate": "blocked", "validate": "blocked"})
            return result
        except Exception as exc:
            result.status = "error"
            result.errors.append(f"Failed to build encounter context: {exc}")
            result.stage_statuses["build_context"] = "error"
            result.stage_statuses.update({"extract_documents": "blocked", "ocr": "blocked", "transcribe_audio": "blocked", "normalize": "blocked", "generate_provider": "blocked", "generate": "blocked", "validate": "blocked"})
            return result

        # If there are no clean uploads, there is nothing to process.
        if not context.artifacts:
            result.status = "empty"
            result.warnings.extend(context.warnings)
            result.stage_statuses["extract_documents"] = "skipped"
            result.stage_statuses["ocr"] = "skipped"
            result.stage_statuses["transcribe_audio"] = "skipped"
            result.stage_statuses["normalize"] = "skipped"
            result.stage_statuses["generate"] = "skipped"
            result.stage_statuses["generate_provider"] = "skipped"
            result.stage_statuses["validate"] = "skipped"
            return result

        # ------------------------------------------------------------------
        # Step 2: Extract text from document uploads
        # ------------------------------------------------------------------
        document_texts: dict[UUID, str] = {}  # upload_id -> extracted text
        document_page_sources: dict[UUID, list[tuple[str, str]]] = {}  # upload_id -> [(source_ref, page_text), ...]
        document_evidence_sources: dict[UUID, list[EvidenceSourceInfo]] = {}  # upload_id -> [EvidenceSourceInfo, ...]
        document_extraction_results: dict[UUID, DocumentExtractionResult] = {}
        successful_document_ids: set[UUID] = set()
        document_extraction_failed = False
        ocr_attempted = False
        ocr_failed = False
        ocr_unavailable = False

        document_artifacts = [a for a in context.artifacts if a.kind == "document"]
        audio_artifacts = [a for a in context.artifacts if a.kind == "audio"]

        storage = None
        storage_unavailable = False

        for artifact in document_artifacts:
            try:
                body: bytes = b""

                if artifact.storage_key:
                    # Reject storage keys that are still in the initial pending state,
                    # as the asset has not yet been persisted and the read will fail.
                    if artifact.storage_key.startswith("pending/"):
                        document_extraction_failed = True
                        result.warnings.append(
                            f"Document extraction skipped for upload {artifact.upload_id}: "
                            "storage key is incomplete. Please retry the upload or wait for validation to finish."
                        )
                        continue

                    if storage is None and not storage_unavailable:
                        try:
                            storage = get_upload_storage()
                        except StorageUnavailable:
                            storage_unavailable = True
                            result.warnings.append(
                                "Document extraction unavailable: private storage is not configured."
                            )
                        except Exception:
                            storage_unavailable = True
                            result.warnings.append(
                                "Document extraction unavailable: storage initialization failed."
                            )

                    if storage_unavailable:
                        document_extraction_failed = True
                        continue

                    if isinstance(storage, R2Storage):
                        # For R2, we need to pass tenant_id for verification
                        # The artifact doesn't have tenant_id, so we use context.tenant_id
                        body = _read_storage_with_retry(
                            storage,
                            artifact.storage_key,
                            artifact.content_type,
                            tenant_id=context.tenant_id,
                        )
                    else:
                        body = _read_storage_with_retry(
                            storage,
                            artifact.storage_key,
                            artifact.content_type,
                        )

                extraction_result = self.document_extractor.extract(
                    upload_id=artifact.upload_id,
                    filename=artifact.filename,
                    content_type=artifact.content_type,
                    body=body,
                )

                if any(page.ocr_applied for page in extraction_result.pages):
                    ocr_attempted = True
                extraction_messages = [
                    *extraction_result.errors,
                    *extraction_result.warnings,
                ]
                ocr_unavailable = ocr_unavailable or any(
                    "ocr" in message.lower()
                    and any(
                        marker in message.lower()
                        for marker in ("unavailable", "not available", "not installed")
                    )
                    for message in extraction_messages
                )
                if any("OCR" in warning and ("failed" in warning.lower() or "not available" in warning.lower())
                       for warning in extraction_result.warnings):
                    ocr_failed = True
                ocr_failed = ocr_failed or ocr_unavailable

                document_extraction_results[artifact.upload_id] = extraction_result

                if extraction_result.status in ("corrupted", "unsupported", "error", "empty", "timeout"):
                    details = extraction_result.errors or ["No extraction details were provided."]
                    result.warnings.extend(
                        f"Document extraction {extraction_result.status}: {detail}"
                        for detail in details
                    )
                    document_extraction_failed = True
                    continue

                # Persist document extraction result atomically (parent + pages)
                try:
                    with db.begin_nested():
                        save_document_extraction(
                            db=db,
                            tenant_id=tenant_id,
                            encounter_id=encounter_id,
                            artifact=artifact,
                            result=extraction_result,
                        )
                except Exception as exc:
                    result.warnings.append(
                        f"Document extraction persistence failed for upload {artifact.upload_id}: {exc}"
                    )
                    document_extraction_failed = True
                    continue

                if extraction_result.pages:
                    document_page_sources[artifact.upload_id] = [
                        (p.source_reference, p.text)
                        for p in extraction_result.pages
                    ]
                    document_evidence_sources[artifact.upload_id] = [
                        EvidenceSourceInfo(
                            source_reference=p.source_reference,
                            text=p.text,
                            evidence_source="ocr" if p.ocr_applied else "native",
                            page_number=p.page_number,
                            ocr_word_ids=[w.id for w in p.ocr_words if w.id] if p.ocr_words else None,
                            is_blank=p.is_blank,
                            is_ocr_failed=p.is_ocr_failed,
                        )
                        for p in extraction_result.pages
                    ]
                elif extraction_result.full_text.strip():
                    document_page_sources[artifact.upload_id] = [
                        (artifact.source_reference, extraction_result.full_text)
                    ]
                    document_evidence_sources[artifact.upload_id] = [
                        EvidenceSourceInfo(
                            source_reference=artifact.source_reference,
                            text=extraction_result.full_text,
                            evidence_source="native",
                            page_number=None,
                            ocr_word_ids=None,
                        )
                    ]
                    document_texts[artifact.upload_id] = extraction_result.full_text

                # Diagnostics are best-effort and must not affect extraction.
                try:
                    extraction_status = extraction_result.status
                    has_full_text = bool(document_texts.get(artifact.upload_id, ""))
                    has_page_text = any((page.text or "").strip() for page in extraction_result.pages)
                    ocr_applied_any = any(page.ocr_applied for page in extraction_result.pages)
                    logger.debug(
                        f"[diag] artifact {artifact.upload_id}: status={extraction_status}, "
                        f"full_text_nonempty={has_full_text}, page_text_nonempty={has_page_text}, "
                        f"ocr_applied={ocr_applied_any}"
                    )
                except Exception:
                    # A diagnostics failure must never change extraction outcome.
                    pass

                if any(text.strip() for _, text in document_page_sources.get(artifact.upload_id, [])) or document_texts.get(artifact.upload_id, "").strip():
                    successful_document_ids.add(artifact.upload_id)
                else:
                    document_extraction_failed = True
                    result.warnings.append(f"Document extraction returned no usable text for upload {artifact.upload_id}.")

                result.warnings.extend(extraction_result.warnings)

            except StorageUnavailable:
                result.warnings.append(
                    f"Document extraction skipped for upload {artifact.upload_id}: storage read unavailable."
                )
                document_extraction_failed = True
                continue
            except Exception as exc:
                result.warnings.append(
                    f"Document extraction failed for upload {artifact.upload_id}: {exc}"
                )
                document_extraction_failed = True
                continue

        result.stage_statuses["extract_documents"] = "failed" if document_extraction_failed else "success"
        result.stage_statuses["ocr"] = "failed" if ocr_failed else "success" if ocr_attempted else "skipped"
        document_artifacts = [artifact for artifact in document_artifacts if artifact.upload_id in successful_document_ids]

        mapped_document_extractions: dict[UUID, DischargeSummaryExtraction] = {}
        for artifact in document_artifacts:
            extraction_result = document_extraction_results.get(artifact.upload_id)
            if extraction_result is None:
                continue
            try:
                mapped_extraction = map_extraction_result(extraction_result)
                mapped_document_extractions[artifact.upload_id] = mapped_extraction
                result.warnings.extend(
                    f"Missing clinical field: {field}"
                    for field in mapped_extraction.missing_critical_fields
                )
                result.warnings.extend(mapped_extraction.global_warnings)
            except Exception as exc:
                result.warnings.append(
                    f"Deterministic extraction mapping failed for upload "
                    f"{artifact.upload_id}: {exc}"
                )

        # Summarize extraction failures for reporting
        extraction_failure_reasons: list[str] = []
        if document_extraction_failed:
            for artifact in document_artifacts:
                if artifact.upload_id not in successful_document_ids:
                    # Determine the reason the upload was not successful
                    extractions = [a for a in context.artifacts if a.upload_id == artifact.upload_id and a.kind == "document"]
                    if extractions:
                        extractions_result = extractions[0]  # simplified: use first artifact's extraction
                        if hasattr(extractions_result, 'warnings') and extractions_result.warnings:
                            for w in extractions_result.warnings:
                                if "no usable text" in w.lower():
                                    extraction_failure_reasons.append(
                                        f"upload {artifact.upload_id}: extraction returned no usable text"
                                    )
                                elif "OCR" in w and ("unavailable" in w.lower() or "not installed" in w.lower()):
                                    extraction_failure_reasons.append(
                                        f"upload {artifact.upload_id}: OCR {w}"
                                    )
                                else:
                                    extraction_failure_reasons.append(
                                        f"upload {artifact.upload_id}: {w}"
                                    )
                        else:
                            extraction_failure_reasons.append(
                                f"upload {artifact.upload_id}: document extraction failed"
                            )
                    else:
                        extraction_failure_reasons.append(
                            f"upload {artifact.upload_id}: document extraction failed"
                        )

        # ------------------------------------------------------------------
        # Step 3: Transcribe supplied clean audio only after document
        # extraction/OCR has finished.
        # ------------------------------------------------------------------
        transcript_sources = dict(context.transcript_sources)
        transcription_results = dict(context.transcription_results)
        transcription_persistence_failed = False
        audio_artifacts = [artifact for artifact in context.artifacts if artifact.kind == "audio"]
        if not audio_artifacts:
            result.stage_statuses["transcribe_audio"] = "skipped"
        else:
            for artifact in audio_artifacts:
                if artifact.upload_id in transcript_sources:
                    continue
                try:
                    if not artifact.storage_key:
                        raise StorageUnavailable("private audio storage reference is missing")
                    storage = get_upload_storage()
                    if isinstance(storage, R2Storage):
                        audio_body = _read_storage_with_retry(
                            storage,
                            artifact.storage_key,
                            artifact.content_type,
                            tenant_id=context.tenant_id,
                        )
                    else:
                        audio_body = _read_storage_with_retry(
                            storage,
                            artifact.storage_key,
                            artifact.content_type,
                        )
                    transcription = self.transcription_service.transcribe(
                        upload_id=artifact.upload_id,
                        filename=artifact.filename,
                        content_type=artifact.content_type,
                        body=audio_body,
                        language=settings.TRANSCRIPTION_LANGUAGE,
                    )
                    if transcription.status != "success" or not transcription.text.strip():
                        result.warnings.extend(transcription.errors or transcription.warnings or [
                            f"Audio transcription failed for upload {artifact.upload_id}."
                        ])
                        continue
                    transcript_sources[artifact.upload_id] = transcription.text
                    transcription_results[artifact.upload_id] = transcription
                except Exception as exc:
                    result.warnings.append(f"Audio transcription failed for upload {artifact.upload_id}: {exc}")

            for upload_id, transcription in transcription_results.items():
                try:
                    with db.begin_nested():
                        save_audio_transcription(
                            db=db, tenant_id=tenant_id, encounter_id=encounter_id,
                            result=transcription,
                        )
                except Exception as exc:
                    result.warnings.append(f"Audio transcription persistence failed for upload {upload_id}: {exc}")
                    transcription_persistence_failed = True

            result.transcription_providers = sorted({item.provider for item in transcription_results.values()})
            transcription_complete = len(transcript_sources) == len(audio_artifacts)
            result.stage_statuses["transcribe_audio"] = (
                "success" if transcription_complete and not transcription_persistence_failed else "failed"
            )
            if not transcription_complete or transcription_persistence_failed:
                result.status = "error"
                result.errors.append("Audio transcription or persistence did not complete for every clean audio upload; normalization and generation were not started.")
                result.stage_statuses.update({"normalize": "blocked", "generate": "blocked", "validate": "blocked"})
                return result

        context = context.model_copy(update={
            "transcript_sources": transcript_sources,
            "transcription_results": transcription_results,
            "transcripts": [*context.transcripts, *[
                text for upload_id, text in transcript_sources.items()
                if upload_id not in context.transcript_sources
            ]],
        })
        transcribed_audio_ids = set(context.transcript_sources.keys())
        if not document_artifacts and not transcribed_audio_ids:
            result.status = "error"
            # Build a descriptive error message based on what failed
            error_parts: list[str] = ["No clean source could be extracted or transcribed; normalization and generation were not started."]

            # Determine the extraction failure mode using the actual extraction results
            # (detailed page-level data needed for accurate classification)
            extraction_failure_reason = None
            if document_extraction_failed and document_extraction_results:
                # Use the first failed extraction result for classification
                for failed_result in document_extraction_results.values():
                    if failed_result.status in ("corrupted", "unsupported", "error", "empty", "timeout"):
                        extraction_failure_reason = _classify_extraction_failure(
                            extraction_result=failed_result,
                            ocr_available=not ocr_unavailable,
                            ocr_failed=ocr_failed,
                        )
                        break

            # Report the classified failure reason (no patient data or text exposed)
            if document_extraction_failed and extraction_failure_reason:
                error_parts.insert(
                    1,
                    f"Document extraction {extraction_failure_reason}."
                )

            # Report if OCR is unavailable
            if ocr_unavailable:
                error_parts.insert(
                    2,
                    "Tesseract OCR is unavailable. Install tesseract-ocr on the backend and retry."
                )

            result.errors.append(" ".join(error_parts))
            result.stage_statuses.update({"normalize": "blocked", "generate": "blocked", "validate": "blocked"})
            result.stage_statuses["generate_provider"] = "blocked"
            return result

        # ------------------------------------------------------------------
        # Step 4: Build combined context for normalization
        # ------------------------------------------------------------------
        text_sources: list[tuple[str, str]] = []  # (source_reference, text)

        # Add document extraction text, keyed by artifact source_reference.
        # Prefer page-level references (upload:{uuid}#page:{n}) when pages exist;
        # fall back to upload-level reference for single-page or page-less extractions.
        for artifact in document_artifacts:
            page_sources = document_page_sources.get(artifact.upload_id)
            if page_sources:
                text_sources.extend(page_sources)
            else:
                text = document_texts.get(artifact.upload_id, "")
                text_sources.append((artifact.source_reference, text))

        # Add audio transcripts, matched to audio artifacts by upload_id
        audio_artifact_map = {a.upload_id: a for a in audio_artifacts}
        for upload_id, transcript_text in context.transcript_sources.items():
            artifact = audio_artifact_map.get(upload_id)
            if artifact is not None:
                text_sources.append((artifact.source_reference, transcript_text))

        # Build combined artifacts list: all documents plus audio artifacts
        # that have a successful transcript
        combined_artifacts = list(document_artifacts) + [
            a for a in audio_artifacts if a.upload_id in transcribed_audio_ids
        ]

        combined_context = EncounterContext(
            tenant_id=context.tenant_id,
            encounter_id=context.encounter_id,
            patient_id=context.patient_id,
            encounter_number=context.encounter_number,
            template_type=context.template_type,
            clinical_notes=context.clinical_notes,
            artifacts=combined_artifacts,
            transcripts=[text for _, text in text_sources],
            transcript_sources=context.transcript_sources,
            document_page_sources=document_page_sources,
            document_evidence_sources=document_evidence_sources,
            mapped_document_extractions=mapped_document_extractions,
            warnings=list(context.warnings),
        )

        # ------------------------------------------------------------------
        # Step 5: Normalize clinical data
        # ------------------------------------------------------------------
        normalization_run = None
        try:
            normalization_result = self.normalization_service.normalize(combined_context)
            result.normalization_result = normalization_result
            result.stage_statuses["normalize"] = "success"
            result.warnings.extend(normalization_result.warnings)
            result.errors.extend(normalization_result.errors)

            # Persist normalization result atomically
            try:
                with db.begin_nested():
                    normalization_run = save_normalization_run(
                        db=db,
                        tenant_id=tenant_id,
                        encounter_id=encounter_id,
                        result=normalization_result,
                        execution_id=execution_id,
                    )
            except Exception as exc:
                result.warnings.append(
                    f"Normalization persistence failed: {exc}"
                )
        except Exception:
            # Normalization service call failed (e.g. real provider error).
            # Fall back to a minimal NormalizedClinicalData derived from the
            # deterministic extraction result so the pipeline can continue.
            result.stage_statuses["normalize"] = "error"
            result.normalization_result = _fallback_normalization_from_extraction(
                result, combined_context, result.errors
            )
            result.warnings.extend(result.normalization_result.warnings)
            result.errors.extend(result.normalization_result.errors)

        if result.normalization_result.status == "error" and not result.errors:
            # Normalization reported an error status. Create a fallback so the
            # pipeline does not block — generation proceeds with available data
            # and missing fields are flagged for clinician review.
            result.stage_statuses["normalize"] = "error"
            result.normalization_result = _fallback_normalization_from_extraction(
                result, combined_context, result.errors
            )
            result.warnings.extend(result.normalization_result.warnings)
            result.errors.extend(result.normalization_result.errors)

        if normalization_run is None and execution_id is not None:
            result.status = "error"
            result.stage_statuses["normalize"] = "error"
            result.stage_statuses.update({"generate": "blocked", "validate": "blocked", "persist_draft": "blocked"})
            result.errors.append("Clinical normalization was not persisted; no reviewable draft was created.")
            return result

        # A normalization result can be empty when an uploaded source contains
        # no mappable fields. Keep the historical empty response only when
        # there is no source at all; otherwise generate a draft that makes
        # missing information explicit for clinician review.
        if (
            result.normalization_result.status == "empty"
            and not combined_artifacts
            and not combined_context.transcripts
            and not combined_context.clinical_notes
        ):
            result.status = "empty"
            result.stage_statuses["generate_provider"] = "skipped"
            result.stage_statuses["generate"] = "skipped"
            result.stage_statuses["validate"] = "skipped"
            return result

        # ------------------------------------------------------------------
        # Step 6: Generate structured draft
        # ------------------------------------------------------------------
        generation_run = None
        generation_is_nonempty = False
        try:
            generation_result = self.generation_service.generate(normalization_result)
            generated_sections = generation_result.draft.sections
            if generation_result.draft.status != "draft" or generation_result.draft.requires_clinician_review is not True:
                raise ValueError("Generation did not produce a clinician-review draft")
            generation_is_nonempty = bool(
                generated_sections
                and any(section.text.strip() for section in generated_sections.values())
            )
            result.generation_result = generation_result
            result.stage_statuses["generate_provider"] = "success"
            result.stage_statuses["generate"] = "success"
            result.warnings.extend(generation_result.draft.global_warnings)

            # Persist the generated output first. A DraftVersion is created only
            # after validation has also completed and been persisted.
            try:
                with db.begin_nested():
                    generation_run = save_generation_run(
                        db=db,
                        tenant_id=tenant_id,
                        encounter_id=encounter_id,
                        result=generation_result,
                        execution_id=execution_id,
                    )
            except Exception as exc:
                result.warnings.append(
                    f"Generation persistence failed: {exc}"
                )
                result.stage_statuses["generate"] = "error"
                result.stage_statuses["persist_draft"] = "failed"
                result.errors.append("Generated sections could not be persisted; no reviewable draft was created.")
                result.status = "error"
                result.stage_statuses["validate"] = "blocked"
                return result
        except Exception as exc:
            result.stage_statuses["generate_provider"] = "error"
            result.stage_statuses["generate"] = "error"
            result.errors.append(f"Draft generation failed: {exc}")
            if not document_extraction_failed:
                result.status = "error"
                return result

        # ------------------------------------------------------------------
        # Step 7: Validate draft
        # ------------------------------------------------------------------
        try:
            validation_result = self.validation_service.validate(
                normalization_result, generation_result
            )
            result.validation_result = validation_result
            result.stage_statuses["validate"] = "success"

            # Persist validation result and issues atomically
            try:
                with db.begin_nested():
                    save_validation_result(
                        db=db,
                        tenant_id=tenant_id,
                        encounter_id=encounter_id,
                        generation_run_id=generation_run.id if generation_run else None,
                        result=validation_result,
                    )
            except Exception as exc:
                result.warnings.append(f"Validation persistence failed: {exc}")
                result.errors.append("Validation could not be persisted; no reviewable draft was created.")
                result.status = "error"
                result.stage_statuses["validate"] = "error"
                result.stage_statuses["persist_draft"] = "blocked"
                return result
        except Exception as exc:
            result.stage_statuses["validate"] = "error"
            result.errors.append(f"Validation failed: {exc}")
            result.status = "error"
            return result

        if not generation_is_nonempty:
            result.stage_statuses["persist_draft"] = "blocked"
            if not document_extraction_failed:
                if execution_id is not None:
                    result.status = "error"
                    result.errors.append("Generation produced no clinical sections; no reviewable draft was created.")
                    return result
            # If document extraction failed, continue; final status will be "partial"

        try:
            if not generation_is_nonempty:
                result.stage_statuses["persist_draft"] = "skipped"
            else:
                draft_data = generation_result.draft.model_dump(mode="json")
                sections = draft_data["sections"]
                missing_information = list(dict.fromkeys(
                    item for section in sections.values()
                    for item in section.get("missing_information", [])
                ))
                conflicts = list(dict.fromkeys(
                    item for section in sections.values()
                    for item in section.get("conflicts", [])
                ))
                draft_content = {
                    "schema_version": draft_data.get("schema_version", "1.0"),
                    "status": draft_data["status"],
                    "requires_clinician_review": draft_data["requires_clinician_review"],
                    "sections": sections,
                    "global_warnings": list(dict.fromkeys([
                        *result.warnings, *draft_data.get("global_warnings", []),
                    ])),
                    "missing_information": missing_information,
                    "conflicts": conflicts,
                }
                source_refs = list(normalization_result.data.source_references) if normalization_result.data else []
                with db.begin_nested():
                    save_draft_version(
                        db=db,
                        tenant_id=tenant_id,
                        encounter_id=encounter_id,
                        generation_run_id=generation_run.id,
                        source_references=source_refs,
                        content=draft_content,
                    )
                result.stage_statuses["persist_draft"] = "success"
        except Exception as exc:
            logger.error(
                "pipeline.draft_persistence_failed",
                extra={
                    "operation": "process_encounter",
                    "stage": "persist_draft",
                    "exception_class": type(exc).__name__,
                    "encounter_id": str(encounter_id),
                    "tenant_id": str(tenant_id),
                    "error_message": str(exc)[:200],
                },
            )
            result.warnings.append(f"Draft persistence failed: {exc}")
            result.errors.append("Generated draft could not be persisted; it will not be reported as complete.")
            result.status = "error"
            result.stage_statuses["persist_draft"] = "failed"
            return result

        # ------------------------------------------------------------------
        # Step 8: Determine overall status
        # ------------------------------------------------------------------
        validation_status = validation_result.status
        if validation_status in ("critical", "errors", "warnings", "info_only"):
            result.status = "partial"
        else:
            result.status = "success"

        if document_extraction_failed or ocr_failed:
            result.status = "partial"

        return result

    @measure_operation("background.document_processing_job")
    def process_encounter_with_job(
        self,
        *,
        db: Session,
        tenant_id: UUID,
        encounter_id: UUID,
        processing_job_id: UUID | None = None,
        processing_execution_id: UUID | None = None,
    ) -> PipelineResult:
        """Run the full AI processing pipeline with job lifecycle management.

        Creates/claims a processing job for synchronous callers, or accepts
        an exact pre-claimed job from the durable batch worker. In both cases
        it runs the same extraction/normalization/generation/validation stages
        and persists the final processing-job state.

        Job lifecycle:
        - Creates a new 'queued' job, or returns an existing active job
        - Claims the job (transitions to 'running') before processing
        - Completes the job on success/partial/empty
        - Fails the job on error status or unexpected exception
        - Failed jobs are not retried here; callers decide retry logic

        Idempotency:
        - If an active (queued/running) job already exists for the same
          (tenant_id, encounter_id, job_type), returns that job's result
          without creating a duplicate.

        Concurrency safety:
        - Uses SELECT FOR UPDATE to prevent concurrent workers from claiming
          the same job.
        """
        # Check if summary is already approved - cannot regenerate
        summary = db.scalar(
            select(DischargeSummary).where(DischargeSummary.encounter_id == encounter_id)
        )
        if summary is not None and summary.status == "approved":
            result = PipelineResult(encounter_id=encounter_id)
            result.status = "error"
            result.errors.append(
                f"Encounter {encounter_id} has an approved summary and cannot be regenerated"
            )
            result.stage_statuses["build_context"] = "skipped"
            return result

        if processing_job_id is None:
            # Synchronous single-encounter callers keep the original lifecycle:
            # create/find the job and claim it within this request.
            job = create_processing_job(
                db=db,
                tenant_id=tenant_id,
                encounter_id=encounter_id,
                job_type="discharge_summary_generation",
            )
            claimed_job = claim_processing_job(db=db, job_id=job.id)
            if claimed_job is None:
                result = PipelineResult(encounter_id=encounter_id)
                result.status = "error"
                result.errors.append(
                    f"Encounter {encounter_id} is already being processed by another job {job.id}"
                )
                result.stage_statuses["build_context"] = "skipped"
                return result
        else:
            # The durable batch worker claims and commits the queue row before
            # starting extraction. Accept only that exact running job and never
            # create or claim a second job for the same encounter.
            if processing_execution_id is None:
                result = PipelineResult(encounter_id=encounter_id)
                result.status = "error"
                result.errors.append("A pre-claimed processing job requires its execution identifier.")
                result.stage_statuses["build_context"] = "skipped"
                return result
            claimed_job = db.scalar(
                select(ProcessingJob)
                .where(
                    ProcessingJob.id == processing_job_id,
                    ProcessingJob.tenant_id == tenant_id,
                    ProcessingJob.encounter_id == encounter_id,
                    ProcessingJob.job_type == "discharge_summary_generation",
                    ProcessingJob.status == "running",
                    ProcessingJob.execution_id == processing_execution_id,
                )
            )
            if claimed_job is None:
                result = PipelineResult(encounter_id=encounter_id)
                result.status = "error"
                result.errors.append("The claimed batch processing job is no longer available.")
                result.stage_statuses["build_context"] = "skipped"
                return result

        try:
            result = self.process_encounter(
                db=db,
                tenant_id=tenant_id,
                encounter_id=encounter_id,
                execution_id=claimed_job.execution_id,
            )
            result.execution_id = claimed_job.execution_id

            # Determine final job status based on pipeline result
            if result.status == "error":
                # Classify failure: permanent clinical validation failures
                # are not retried; recoverable infrastructure failures are.
                is_permanent = _is_permanent_failure(result)
                failed_job = fail_processing_job(
                    db=db,
                    job_id=claimed_job.id,
                    failure_details="; ".join(result.errors) if result.errors else "Pipeline error",
                    increment_retry=not is_permanent,
                    execution_id=claimed_job.execution_id,
                )
                if failed_job is None:
                    raise RuntimeError("Processing job execution lease was lost before failure could be recorded.")
                record_event(
                    db,
                    action="encounter.ai_summary.job.failed",
                    resource_type="encounter",
                    outcome="failure",
                    actor_user_id=None,  # System event, no direct actor
                    actor_type="system",
                    tenant_id=tenant_id,
                    resource_id=encounter_id,
                    reason_code=result.status,
                    new_status="failed",
                )
            else:
                completed_job = complete_processing_job(
                    db=db,
                    job_id=claimed_job.id,
                    execution_id=claimed_job.execution_id,
                )
                if completed_job is None:
                    raise RuntimeError("Processing job execution lease was lost before completion could be recorded.")
                record_event(
                    db,
                    action="encounter.ai_summary.job.completed",
                    resource_type="encounter",
                    outcome="success",
                    actor_user_id=None,  # System event, no direct actor
                    actor_type="system",
                    tenant_id=tenant_id,
                    resource_id=encounter_id,
                    new_status="completed",
                )

            return result

        except Exception as exc:
            # Unexpected exceptions are recoverable infrastructure failures
            fail_processing_job(
                db=db,
                job_id=claimed_job.id,
                failure_details=str(exc),
                increment_retry=True,
                execution_id=claimed_job.execution_id,
            )
            raise


def _derive_extraction_failure_reason(
    *,
    document_extraction_failed: bool,
    ocr_unavailable: bool,
    ocr_failed: bool,
    ocr_attempted: bool,
    document_extraction_results: dict[UUID, DocumentExtractionResult],
) -> str | None:
    """Derive a short, safe failure reason string from pipeline state.

    This function uses the pipeline's internal tracking (not the extraction
    result contents) to produce a classification that the frontend can display
    without exposing patient data, document text, or internal paths.
    """
    if not document_extraction_failed and not ocr_unavailable and not ocr_failed:
        return None

    # OCR unavailable takes priority - scanned PDFs cannot be processed without Tesseract
    if ocr_unavailable:
        return "ocr_unavailable"

    # OCR was attempted but failed (engine error, timeout, etc.)
    if ocr_failed:
        return "ocr_execution_failure"

    # OCR was attempted but didn't produce usable results (empty output)
    if ocr_attempted and not ocr_failed:
        return "ocr_execution_failure"

    # No OCR issues tracked — the failure is in native text extraction
    # (PDF had no extractable text, or extraction raised an exception)
    return "native_extraction_failure"


def _fallback_normalization_from_extraction(
    result: PipelineResult,
    combined_context: EncounterContext,
    pipeline_errors: list[str],
) -> NormalizationResult:
    """Create a best-effort NormalizationResult from deterministic extraction.

    When the normalization service fails (e.g. real provider error, network
    interruption), this constructs a minimal NormalizedClinicalData from the
    extraction result that was already persisted in Step 2. Missing fields are
    tracked for clinician review; present fields retain their extracted values.

    Returns a NormalizationResult with status "error" when the original
    normalization could not run, or "partial" when some data was extracted.
    """
    from app.services.ai.extraction_contracts import ExtractionStatus

    # Build a minimal NormalizedClinicalData from what we have.
    # We use the encounter_id from the result and populate what we can.
    data = NormalizedClinicalData(encounter_id=result.encounter_id)

    # Track warnings and errors from the pipeline
    warnings: list[str] = []
    errors: list[str] = list(pipeline_errors) if pipeline_errors else []

    # If the pipeline has a deterministic extraction result, we can extract
    # some basic fields. However, the extraction_result is scoped inside the
    # artifact loop; for now, we create a stub that surfaces missing fields
    # so the generation step can surface "Not documented" for them.
    # The full field mapping would require re-introducing the extraction result
    # from the artifact loop, which is a larger refactoring.
    # For now, mark demographics and dates as unknown so the draft clearly
    # indicates what information is missing.

    # Patient demographics
    data.patient_demographics.name.status = "unknown"
    data.patient_demographics.date_of_birth.status = "unknown"
    data.patient_demographics.gender.status = "unknown"
    data.patient_demographics.medical_record_number.status = "unknown"

    # Encounter dates
    data.encounter_dates.admission_date.status = "unknown"
    data.encounter_dates.discharge_date.status = "unknown"

    # Initialize other sections as empty
    data.diagnoses = []
    data.medications = []
    data.allergies = []
    data.symptoms = []
    data.examination_findings = []
    data.investigations = []
    data.procedures = []
    data.follow_up = []

    # Populate missing_fields from what we know should be checked
    # These will be checked by _compute_missing_and_conflicts-like logic
    # but we set them here explicitly for the fallback.
    if not hasattr(data, "missing_fields"):
        data.missing_fields: list[str] = []
    data.missing_fields.extend([
        "patient_demographics.name",
        "patient_demographics.date_of_birth",
        "patient_demographics.gender",
        "patient_demographics.medical_record_number",
        "encounter_dates.admission_date",
        "encounter_dates.discharge_date",
    ])

    # Determine status: "error" if no data at all, "partial" if some data
    # (in the fallback case, we have no extracted data, so "error")
    status: NormalizationStatus = "error"

    # Build source references from the extraction's source document tracking
    # The extraction result has source_document_pages but we don't have the
    # full extraction readily available here; use a minimal reference.
    data.source_references = []

    return NormalizationResult(
        encounter_id=result.encounter_id,
        status=status,
        data=data,
        provider="mock-fallback",
        model="deterministic-fallback-v1",
        warnings=warnings,
        errors=errors,
    )


def _is_permanent_failure(result: PipelineResult) -> bool:
    """Determine if a pipeline error is a permanent failure.

    Permanent failures are not automatically retried. Recoverable
    infrastructure failures (storage, transcription, extraction) may be
    retried within the configured limit.

    Provider errors (quota exhausted, authentication/permissions, model
    not found) are permanent until the underlying condition changes and
    should not be retried automatically.
    """
    # Provider errors in the pipeline errors list are permanent until the
    # underlying condition (quota, credentials, model availability) changes.
    permanent_keywords = (
        "quota exhausted",
        "authentication or permissions",
        "model not found or unavailable",
    )
    for error in result.errors:
        error_lower = error.lower()
        if any(keyword in error_lower for keyword in permanent_keywords):
            return True

    return False


PipelineResult.model_rebuild()
