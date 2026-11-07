from __future__ import annotations

from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.orm import Session

from app.services.ai.contracts import EncounterContext, GenerationResult
from app.services.ai.document_extractor import DocumentExtractorService
from app.services.ai.extraction_contracts import DocumentExtractionResult
from app.services.ai.generation_service import GenerationService
from app.services.ai.normalization_contracts import NormalizationResult
from app.services.ai.normalization_service import NormalizationServiceInterface
from app.services.ai.transcription_service import TranscriptionService
from app.services.ai.validation_service import ValidationService
from app.services.ai.validation_contracts import ValidationResult
from app.services.ai.context import build_encounter_context
from app.services.cloudinary_upload_storage import CloudinaryUploadStorage
from app.services.storage import StorageUnavailable


class PipelineResult(BaseModel):
    """Result of running the full AI processing pipeline for an encounter.

    Combines the outputs of normalization, generation, and validation
    into a single result object for downstream consumption.
    """

    model_config = ConfigDict(extra="forbid")

    encounter_id: UUID
    status: str = "success"  # "success", "partial", "empty", "error"
    normalization_result: NormalizationResult | None = None
    generation_result: GenerationResult | None = None
    validation_result: ValidationResult | None = None
    warnings: list[str] = Field(default_factory=list)
    errors: list[str] = Field(default_factory=list)
    stage_statuses: dict[str, str] = Field(default_factory=dict)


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
    ) -> PipelineResult:
        """Run the full AI processing pipeline for an encounter.

        Args:
            db: SQLAlchemy session.
            tenant_id: Tenant scope.
            encounter_id: Encounter scope.

        Returns:
            PipelineResult with normalization, generation, and validation
            results, plus accumulated warnings and errors.
        """
        result = PipelineResult(encounter_id=encounter_id)

        # ------------------------------------------------------------------
        # Step 1: Build encounter context (uploads + audio transcriptions)
        # ------------------------------------------------------------------
        try:
            context = build_encounter_context(
                db=db,
                tenant_id=tenant_id,
                encounter_id=encounter_id,
                transcription_service=self.transcription_service,
            )
            result.stage_statuses["build_context"] = "success"
            result.warnings.extend(context.warnings)
        except LookupError:
            result.status = "error"
            result.errors.append(f"Encounter {encounter_id} not found")
            result.stage_statuses["build_context"] = "error"
            return result
        except Exception as exc:
            result.status = "error"
            result.errors.append(f"Failed to build encounter context: {exc}")
            result.stage_statuses["build_context"] = "error"
            return result

        # If there are no clean uploads, there is nothing to process.
        if not context.artifacts:
            result.status = "empty"
            result.warnings.extend(context.warnings)
            result.stage_statuses["extract_documents"] = "skipped"
            result.stage_statuses["normalize"] = "skipped"
            result.stage_statuses["generate"] = "skipped"
            result.stage_statuses["validate"] = "skipped"
            return result

        # ------------------------------------------------------------------
        # Step 2: Extract text from document uploads
        # ------------------------------------------------------------------
        document_texts: dict[UUID, str] = {}  # upload_id -> extracted text
        document_page_sources: dict[UUID, list[tuple[str, str]]] = {}  # upload_id -> [(source_ref, page_text), ...]
        document_extraction_failed = False

        document_artifacts = [a for a in context.artifacts if a.kind == "document"]
        audio_artifacts = [a for a in context.artifacts if a.kind == "audio"]

        storage = None
        storage_unavailable = False

        for artifact in document_artifacts:
            try:
                body: bytes = b""

                if artifact.storage_key:
                    if storage is None and not storage_unavailable:
                        try:
                            storage = CloudinaryUploadStorage()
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

                    body = storage.read_private_object(artifact.storage_key, artifact.content_type)

                extraction_result = self.document_extractor.extract(
                    upload_id=artifact.upload_id,
                    filename=artifact.filename,
                    content_type=artifact.content_type,
                    body=body,
                )

                if extraction_result.status in ("corrupted", "unsupported", "error"):
                    result.warnings.extend(extraction_result.errors)
                    document_extraction_failed = True
                    continue

                if extraction_result.pages:
                    document_page_sources[artifact.upload_id] = [
                        (p.source_reference, p.text)
                        for p in extraction_result.pages
                        if p.text.strip()
                    ]
                elif extraction_result.full_text.strip():
                    document_page_sources[artifact.upload_id] = [
                        (artifact.source_reference, extraction_result.full_text)
                    ]
                    document_texts[artifact.upload_id] = extraction_result.full_text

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

        # ------------------------------------------------------------------
        # Step 3: Build combined context for normalization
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
        transcribed_audio_ids = set(context.transcript_sources.keys())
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
            warnings=list(context.warnings),
        )

        # ------------------------------------------------------------------
        # Step 4: Normalize clinical data
        # ------------------------------------------------------------------
        try:
            normalization_result = self.normalization_service.normalize(combined_context)
            result.normalization_result = normalization_result
            result.stage_statuses["normalize"] = "success"
            result.warnings.extend(normalization_result.warnings)
            result.errors.extend(normalization_result.errors)
        except Exception as exc:
            result.stage_statuses["normalize"] = "error"
            result.errors.append(f"Normalization failed: {exc}")
            result.status = "error"
            return result

        # If there is no usable clinical data, stop here.
        if normalization_result.status == "empty":
            result.status = "empty"
            result.stage_statuses["generate"] = "skipped"
            result.stage_statuses["validate"] = "skipped"
            return result

        # ------------------------------------------------------------------
        # Step 5: Generate structured draft
        # ------------------------------------------------------------------
        try:
            generation_result = self.generation_service.generate(normalization_result)
            result.generation_result = generation_result
            result.stage_statuses["generate"] = "success"
            result.warnings.extend(generation_result.draft.global_warnings)
        except Exception as exc:
            result.stage_statuses["generate"] = "error"
            result.errors.append(f"Draft generation failed: {exc}")
            result.status = "error"
            return result

        # ------------------------------------------------------------------
        # Step 6: Validate draft
        # ------------------------------------------------------------------
        try:
            validation_result = self.validation_service.validate(
                normalization_result, generation_result
            )
            result.validation_result = validation_result
            result.stage_statuses["validate"] = "success"
        except Exception as exc:
            result.stage_statuses["validate"] = "error"
            result.errors.append(f"Validation failed: {exc}")
            result.status = "error"
            return result

        # ------------------------------------------------------------------
        # Step 7: Determine overall status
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

        return result


PipelineResult.model_rebuild()
