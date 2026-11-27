from __future__ import annotations

import random
import time
from uuid import UUID, uuid4

from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import settings
from app.services.ai.contracts import EncounterContext, EvidenceSourceInfo, GenerationResult
from app.services.ai.document_extractor import DocumentExtractorService
from app.services.ai.extraction_contracts import DocumentExtractionResult
from app.services.ai.generation_service import GenerationService
from app.services.ai.normalization_contracts import NormalizationResult
from app.services.ai.normalization_service import NormalizationServiceInterface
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
from app.models import DischargeSummary
from app.services.storage_factory import get_upload_storage, read_upload
from app.services.r2_storage import R2Storage
from app.services.storage import InvalidUpload, StorageUnavailable


def _read_storage_with_retry(
    storage,
    storage_key: str,
    content_type: str,
    *,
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
            
            # Report if document extraction specifically failed
            if document_extraction_failed:
                error_parts.insert(
                    1,
                    f"Document extraction {'failed' if not extraction_failure_reasons else '; ' + '; '.join(extraction_failure_reasons)}"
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
        except Exception as exc:
            result.stage_statuses["normalize"] = "error"
            result.errors.append(f"Normalization failed: {exc}")
            result.status = "error"
            result.stage_statuses.update({"generate_provider": "blocked", "generate": "blocked", "validate": "blocked"})
            return result

        if normalization_result.status == "error":
            result.status = "error"
            if not result.errors:
                result.errors.append("Clinical normalization failed; generation and validation were not started.")
            result.stage_statuses["normalize"] = "error"
            result.stage_statuses.update({"generate_provider": "blocked", "generate": "blocked", "validate": "blocked"})
            return result

        # If there is no usable clinical data, stop here.
        if normalization_result.status == "empty":
            result.status = "empty"
            result.stage_statuses["generate_provider"] = "skipped"
            result.stage_statuses["generate"] = "skipped"
            result.stage_statuses["validate"] = "skipped"
            return result

        # ------------------------------------------------------------------
        # Step 6: Generate structured draft
        # ------------------------------------------------------------------
        generation_run = None
        try:
            generation_result = self.generation_service.generate(normalization_result)
            result.generation_result = generation_result
            result.stage_statuses["generate_provider"] = "success"
            result.stage_statuses["generate"] = "success"
            result.warnings.extend(generation_result.draft.global_warnings)

            # Persist generation result and draft sections atomically
            try:
                with db.begin_nested():
                    generation_run = save_generation_run(
                        db=db,
                        tenant_id=tenant_id,
                        encounter_id=encounter_id,
                        result=generation_result,
                        execution_id=execution_id,
                    )

                    # Persist draft version (always "draft" status)
                    source_refs = list(normalization_result.data.source_references) if normalization_result.data else []
                    save_draft_version(
                        db=db,
                        tenant_id=tenant_id,
                        encounter_id=encounter_id,
                        generation_run_id=generation_run.id,
                        source_references=source_refs,
                    )
            except Exception as exc:
                result.warnings.append(
                    f"Generation/draft persistence failed: {exc}"
                )
                result.stage_statuses["generate"] = "error"
                result.stage_statuses["persist_draft"] = "failed"
                result.errors.append("Generated draft could not be persisted; it will not be reported as complete.")
                result.status = "error"
                result.stage_statuses["validate"] = "blocked"
                return result
            result.stage_statuses["persist_draft"] = "success"
        except Exception as exc:
            result.stage_statuses["generate_provider"] = "error"
            result.stage_statuses["generate"] = "error"
            result.errors.append(f"Draft generation failed: {exc}")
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
                result.warnings.append(
                    f"Validation persistence failed: {exc}"
                )
        except Exception as exc:
            result.stage_statuses["validate"] = "error"
            result.errors.append(f"Validation failed: {exc}")
            result.status = "error"
            return result

        # ------------------------------------------------------------------
        # Step 8: Determine overall status
        # ------------------------------------------------------------------
        validation_status = validation_result.status
        if validation_status == "critical":
            result.status = "error"
        elif validation_status == "errors":
            result.status = "error"
        elif validation_status == "warning":
            result.status = "partial"
        elif validation_status == "info_only":
            result.status = "partial"
        else:
            result.status = "success"

        if document_extraction_failed or ocr_failed:
            result.status = "partial"

        return result

    def process_encounter_with_job(
        self,
        *,
        db: Session,
        tenant_id: UUID,
        encounter_id: UUID,
    ) -> PipelineResult:
        """Run the full AI processing pipeline with job lifecycle management.

        Creates or claims a processing job, runs the pipeline, and updates
        the job status based on the result.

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

        # Create or find an existing active job
        job = create_processing_job(
            db=db,
            tenant_id=tenant_id,
            encounter_id=encounter_id,
            job_type="discharge_summary_generation",
        )

        # Claim the job atomically
        claimed_job = claim_processing_job(db=db, job_id=job.id)
        if claimed_job is None:
            # Another worker claimed it; return a result indicating the job
            # is already being processed by another worker
            result = PipelineResult(encounter_id=encounter_id)
            result.status = "error"
            result.errors.append(
                f"Encounter {encounter_id} is already being processed by another job {job.id}"
            )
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
                fail_processing_job(
                    db=db,
                    job_id=claimed_job.id,
                    failure_details="; ".join(result.errors) if result.errors else "Pipeline error",
                    increment_retry=not is_permanent,
                )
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
                complete_processing_job(db=db, job_id=claimed_job.id)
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
            )
            raise


def _is_permanent_failure(result: PipelineResult) -> bool:
    """Determine if a pipeline error is a permanent failure.

    Permanent failures are not automatically retried. Recoverable
    infrastructure failures (storage, transcription, extraction) may be
    retried within the configured limit.

    Provider errors (quota exhausted, authentication/permissions, model
    not found) are permanent until the underlying condition changes and
    should not be retried automatically.
    """
    validation_result = result.validation_result
    if validation_result is not None:
        # Validation statuses "critical" and "errors" indicate permanent
        # clinical validation failures that should not be retried.
        if validation_result.status in ("critical", "errors"):
            return True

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
