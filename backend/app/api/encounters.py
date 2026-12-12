from datetime import datetime, timezone
from uuid import UUID, uuid4

from pydantic import BaseModel, Field

from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy import and_, not_, select, text
from sqlalchemy.orm import Session, joinedload
from sqlalchemy.orm.attributes import flag_modified

from app.core.authz import (
    AuthenticatedUser,
    get_authenticated_user,
    get_tenant_db,
    get_tenant_id_from_db,
    require_tenant_membership,
)
from app.models import (
    AuditEvent,
    DischargeSummary,
    DoctorReview,
    DraftVersion,
    Encounter,
    GeneratedPDF,
    GenerationRun,
    NormalizationRun,
    Patient,
    ProcessingJob,
    UploadObject,
    ValidationResult,
)
from app.schemas.ai_pipeline import PipelineResponse, PipelineStatusResponse, map_pipeline_result
from app.schemas.encounters import (
    ClinicalValidationResponse,
    DoctorReviewDecisionRequest,
    DraftDetailsResponse, DraftSectionEditRequest, DraftSectionEditResponse, DraftSectionUpdateResponse,
    EncounterCreate, EncounterResponse, EncounterUpdate, FinalizeRequest,
    PDFDownloadResponse, PDFGenerationResponse, SummaryResponse,
)
from app.services.ai.contracts import DraftSection, GenerationResult, StructuredDischargeDraft
from app.services.ai.dependencies import get_pipeline_orchestrator, get_validation_service
from app.services.ai.normalization_contracts import NormalizationResult, NormalizedClinicalData
from app.services.ai.pipeline import PipelineOrchestrator
from app.services.ai.repository import save_validation_result
from app.services.audit import record_event
from app.services.pdf import generate_discharge_summary_pdf, generate_discharge_summary_docx, get_pdf_download_url
from app.services.storage import StorageUnavailable
from app.services.storage_factory import (
    create_word_download_url,
    delete_pdf,
    delete_upload,
    delete_word,
    store_word,
)
from app.services.validation_acknowledgment import (
    acknowledged_findings,
    approval_comments,
    blocking_validation_findings,
    validation_findings,
)

router = APIRouter(prefix="/v1", tags=["encounters"])


def _response(
    encounter: Encounter,
    patient: Patient | None = None,
    draft_version_id: UUID | None = None,
) -> EncounterResponse:
    patient = patient or encounter_patient(encounter, db=None)
    summary = encounter.summary
    return EncounterResponse(
        id=encounter.id, tenant_id=encounter.tenant_id,
        draft_version_id=draft_version_id,
        patient={"id": patient.id, "patient_code": patient.patient_code, "name": patient.name},
        encounter_number=encounter.encounter_number,
        admission_date=encounter.admission_date, discharge_date=encounter.discharge_date,
        department=encounter.department, ward=encounter.ward, bed_number=encounter.bed_number,
        attending_doctor_id=encounter.attending_doctor_id, discharge_type=encounter.discharge_type,
        discharge_condition=encounter.discharge_condition, status=encounter.status,
        created_by_user_id=encounter.created_by_user_id, created_at=encounter.created_at,
        updated_at=encounter.updated_at,
        summary=SummaryResponse(
            id=summary.id, template_type=summary.template_type, clinical_notes=summary.clinical_notes,
            status=summary.status, created_at=summary.created_at, updated_at=summary.updated_at,
        ) if summary else None,
    )


def encounter_patient(_encounter: Encounter, db: Session | None = None) -> Patient:
    raise RuntimeError("Encounter patient must be loaded by the caller")


def _get(db: Session, encounter_id: UUID, tenant_id: UUID | None = None) -> Encounter:
    query = select(Encounter).where(Encounter.id == encounter_id)
    if tenant_id is not None:
        query = query.where(Encounter.tenant_id == tenant_id)
    encounter = db.scalar(query)
    if encounter is None:
        raise HTTPException(status_code=404, detail="Encounter not found")
    return encounter


def _generate_number(db: Session) -> str:
    year = datetime.now(timezone.utc).year
    prefix = f"ENC-{year}-"
    while True:
        candidate = prefix + uuid4().hex[:8].upper()
        exists = db.scalar(select(Encounter.id).where(Encounter.encounter_number == candidate))
        if not exists:
            return candidate


@router.post("/encounters", response_model=EncounterResponse, status_code=status.HTTP_201_CREATED)
def create_encounter(
    payload: EncounterCreate,
    identity: AuthenticatedUser = Depends(get_authenticated_user),
    db: Session = Depends(get_tenant_db),
):
    tenant_id = db.info.get("tenant_id") or get_tenant_id_from_db(db, identity.user.id)
    patient = _patient(db, payload.patient_id, tenant_id, active_only=True, lock=True)
    encounter = Encounter(
        tenant_id=tenant_id, patient_id=patient.id, encounter_number=_generate_number(db),
        admission_date=payload.admission_date, discharge_date=payload.discharge_date,
        department=payload.department, ward=payload.ward, bed_number=payload.bed_number,
        attending_doctor_id=payload.attending_doctor_id, discharge_type=payload.discharge_type,
        discharge_condition=payload.discharge_condition, status="draft", created_by_user_id=identity.user.id,
    )
    db.add(encounter)
    db.flush()
    summary = DischargeSummary(
        tenant_id=tenant_id, patient_id=patient.id, encounter_id=encounter.id,
        template_type=payload.template_type, clinical_notes=payload.clinical_notes,
        status="draft", created_by_user_id=identity.user.id, updated_by_user_id=identity.user.id,
    )
    encounter.summary = summary
    db.add(summary)
    record_event(db, action="encounter.create", resource_type="encounter", outcome="success",
                 actor_user_id=identity.user.id, actor_type="user", tenant_id=tenant_id, resource_id=encounter.id)
    db.commit()
    db.refresh(encounter)
    db.refresh(summary)
    return _response(encounter, patient)


def _patient(
    db: Session, patient_id: UUID, tenant_id: UUID, *, active_only: bool = False, lock: bool = False
) -> Patient:
    query = select(Patient).where(Patient.id == patient_id, Patient.tenant_id == tenant_id)
    if active_only:
        query = query.where(Patient.archived_at.is_(None))
    if lock:
        query = query.with_for_update()
    patient = db.scalar(query)
    if patient is None:
        raise HTTPException(status_code=404, detail="Patient not found")
    return patient


@router.get("/patients/{patient_id}/encounters", response_model=list[EncounterResponse])
def list_patient_encounters(
    patient_id: UUID,
    identity: AuthenticatedUser = Depends(get_authenticated_user),
    db: Session = Depends(get_tenant_db),
):
    tenant_id = db.info.get("tenant_id") or get_tenant_id_from_db(db, identity.user.id)
    patient = _patient(db, patient_id, tenant_id)
    encounters = db.scalars(select(Encounter).where(
        Encounter.patient_id == patient.id, Encounter.tenant_id == tenant_id
    ).order_by(Encounter.created_at.desc())).all()
    return [_response(encounter, patient) for encounter in encounters]


@router.get("/encounters/drafts", response_model=list[EncounterResponse])
def list_drafts(
    identity: AuthenticatedUser = Depends(get_authenticated_user),
    db: Session = Depends(get_tenant_db),
):
    tenant_id = db.info.get("tenant_id") or get_tenant_id_from_db(db, identity.user.id)
    latest_finalized_version_id = (
        select(DraftVersion.id)
        .where(
            DraftVersion.tenant_id == tenant_id,
            DraftVersion.encounter_id == Encounter.id,
            DraftVersion.status == "finalized",
            DraftVersion.finalized_by_user_id.is_not(None),
            DraftVersion.finalized_at.is_not(None),
        )
        .order_by(DraftVersion.version_number.desc())
        .limit(1)
        .correlate(Encounter)
        .scalar_subquery()
    )
    completed_finalized_pdf = select(GeneratedPDF.id).where(
        GeneratedPDF.tenant_id == tenant_id,
        GeneratedPDF.encounter_id == Encounter.id,
        GeneratedPDF.draft_version_id == latest_finalized_version_id,
        GeneratedPDF.status == "completed",
    ).exists()
    successful_finalization = select(AuditEvent.id).where(
        AuditEvent.tenant_id == tenant_id,
        AuditEvent.resource_id == Encounter.id,
        AuditEvent.action == "encounter.summary.finalized",
        AuditEvent.outcome == "success",
    ).exists()
    # Finalization happens before PDF generation. Keep that transition in
    # Drafts until both persisted workflow records confirm completion.
    lifecycle_complete = and_(
        DischargeSummary.status == "finalized",
        completed_finalized_pdf,
        successful_finalization,
    )
    rows = db.execute(
        select(Encounter, Patient)
        .join(
            DischargeSummary,
            (DischargeSummary.encounter_id == Encounter.id)
            & (DischargeSummary.tenant_id == tenant_id),
        )
        .join(Patient, (Patient.id == Encounter.patient_id) & (Patient.tenant_id == tenant_id))
        .options(joinedload(Encounter.summary))
        .where(
            Encounter.tenant_id == tenant_id,
            not_(lifecycle_complete),
        )
        .order_by(Encounter.updated_at.desc())
    ).all()
    return [_response(encounter, patient) for encounter, patient in rows]


@router.get("/encounters/{encounter_id}", response_model=EncounterResponse)
def get_encounter(
    encounter_id: UUID,
    identity: AuthenticatedUser = Depends(get_authenticated_user),
    db: Session = Depends(get_tenant_db),
):
    tenant_id = db.info.get("tenant_id") or get_tenant_id_from_db(db, identity.user.id)
    encounter = _get(db, encounter_id, tenant_id)
    return _response(encounter, db.get(Patient, encounter.patient_id))


def _is_validation_current(
    draft_version: DraftVersion | None,
    validation_result: ValidationResult | None,
) -> bool:
    """Return True when validation_result was executed for draft_version's current revision."""
    if draft_version is None or validation_result is None:
        return False
    if validation_result.generation_run_id != draft_version.generation_id:
        return False
    content = draft_version.content if isinstance(draft_version.content, dict) else {}
    validated_rev = content.get("validated_content_revision")
    if validated_rev is not None:
        return validated_rev == draft_version.content_revision
    return draft_version.content_revision == 1


@router.get(
    "/encounters/{encounter_id}/pipeline-status",
    response_model=PipelineStatusResponse,
    tags=["encounters"],
)
def get_pipeline_status(
    encounter_id: UUID,
    identity: AuthenticatedUser = Depends(get_authenticated_user),
    db: Session = Depends(get_tenant_db),
) -> PipelineStatusResponse:
    """Return the latest persisted AI pipeline status for an encounter.

    Reconstructs workflow state from persisted records so the frontend can
    restore processing status after a refresh without re-running the pipeline.

    Records are correlated to the latest processing execution via
    ProcessingJob.execution_id. NormalizationRun and GenerationRun are
    selected by execution_id so records from different attempts are never
    mixed. DraftVersion and ValidationResult are linked through the selected
    GenerationRun foreign key.

    Tenant-scoped: encounters belonging to another tenant return 404.
    """
    tenant_id = db.info.get("tenant_id") or get_tenant_id_from_db(db, identity.user.id)
    encounter = _get(db, encounter_id, tenant_id)

    summary = encounter.summary

    # Latest processing job for this encounter, deterministic ordering.
    latest_job = db.scalar(
        select(ProcessingJob)
        .where(
            ProcessingJob.encounter_id == encounter_id,
            ProcessingJob.job_type == "discharge_summary_generation",
        )
        .order_by(ProcessingJob.created_at.desc(), ProcessingJob.id.desc())
        .limit(1)
    )

    # Correlate all records to the latest execution UUID. Only records with a
    # non-NULL execution_id can be safely attributed to a specific execution.
    #
    # NULL execution_id is ambiguous: it may mean pre-migration legacy data,
    # a new queued job not yet claimed, a retried job awaiting re-claim, or a
    # direct process_encounter() call without a job. We cannot reliably
    # distinguish these cases, so we never fall back to encounter-level
    # NULL-execution records. Doing so could expose a historical draft as
    # belonging to a current job.
    execution_id = latest_job.execution_id if latest_job else None

    latest_normalization = None
    latest_generation = None
    if execution_id is not None:
        # Correlated mode: select records by execution_id.
        latest_normalization = db.scalar(
            select(NormalizationRun)
            .where(NormalizationRun.execution_id == execution_id)
            .order_by(NormalizationRun.created_at.desc(), NormalizationRun.id.desc())
            .limit(1)
        )
        latest_generation = db.scalar(
            select(GenerationRun)
            .where(GenerationRun.execution_id == execution_id)
            .order_by(GenerationRun.created_at.desc(), GenerationRun.id.desc())
            .limit(1)
        )
    # When execution_id is NULL (or no job exists), latest_normalization and
    # latest_generation remain None. No legacy fallback is performed.

    latest_validation = None
    draft_version = None
    if latest_generation is not None:
        draft_version = db.scalar(
            select(DraftVersion)
            .where(DraftVersion.generation_id == latest_generation.id)
            .limit(1)
        )
        latest_validation = db.scalar(
            select(ValidationResult)
            .where(ValidationResult.generation_run_id == latest_generation.id)
            .limit(1)
        )

    # doctor_review_completed requires a final decision, not mere initiation.
    # 'requested_changes' is an initiated/provisional state, not completion.
    doctor_review_completed = db.scalar(
        select(DoctorReview)
        .where(
            DoctorReview.encounter_id == encounter_id,
            DoctorReview.decision.in_(("approved", "rejected")),
        )
        .limit(1)
    ) is not None

    # Reconstruct stage statuses from persisted records. Never report
    # build_context as success merely because a job exists or because legacy
    # NULL-execution records exist without a current execution.
    stage_statuses: dict[str, str] = {}
    if latest_job is None:
        # No job at all: all stages are not_started. Legacy NULL-execution
        # records are not exposed through this endpoint.
        stage_statuses["build_context"] = "not_started"
        stage_statuses["extract_documents"] = "not_started"
        stage_statuses["ocr"] = "not_started"
        stage_statuses["transcribe_audio"] = "not_started"
        stage_statuses["normalize"] = "not_started"
        stage_statuses["generate_provider"] = "not_started"
        stage_statuses["generate"] = "not_started"
        stage_statuses["validate"] = "not_started"
        overall_job = None
    elif latest_job.status == "queued":
        # A queued job has not executed any stages yet. Future stages are
        # waiting, not skipped; audio is optional for document-only cases.
        stage_statuses.update({
            "build_context": "waiting",
            "extract_documents": "waiting",
            "ocr": "waiting",
            "transcribe_audio": "not_applicable",
            "normalize": "waiting",
            "generate_provider": "waiting",
            "generate": "waiting",
            "validate": "waiting",
        })
        overall_job = "queued"
    elif latest_job.status == "running":
        # There are no per-stage heartbeats yet. Do not report unobserved
        # future stages as skipped while the durable job is still running.
        stage_statuses.update({
            "build_context": "running",
            "extract_documents": "waiting",
            "ocr": "waiting",
            "transcribe_audio": "not_applicable",
            "normalize": "waiting",
            "generate_provider": "waiting",
            "generate": "waiting",
            "validate": "waiting",
        })
        overall_job = "running"
    elif latest_job.status == "completed":
        # build_context was successfully reached; all prior stages are success
        stage_statuses["build_context"] = "success"
        if latest_normalization is not None:
            stage_statuses["extract_documents"] = "success"
            stage_statuses["ocr"] = "success"
            stage_statuses["transcribe_audio"] = "skipped"
            stage_statuses["normalize"] = latest_normalization.status
            stage_statuses["generate_provider"] = (
                "success" if latest_generation else "skipped"
            )
            stage_statuses["generate"] = (
                latest_generation.status if latest_generation else "skipped"
            )
            if latest_validation is not None:
                stage_statuses["validate"] = latest_validation.status
            else:
                stage_statuses["validate"] = "skipped"
        else:
            # A completed job without correlated normalization output is an
            # inconsistent processing result, not a successful set of skips.
            stage_statuses.update({
                "extract_documents": "error",
                "ocr": "not_verified",
                "transcribe_audio": "not_applicable",
                "normalize": "error",
                "generate_provider": "blocked",
                "generate": "blocked",
                "validate": "blocked",
            })
        overall_job = "completed"
    elif latest_job.status == "failed":
        # Job failed: report build_context as error and all relevant stages as failed/skipped
        stage_statuses["build_context"] = "error"
        if latest_normalization is not None:
            stage_statuses["extract_documents"] = "failed"
            stage_statuses["ocr"] = "failed"
            stage_statuses["transcribe_audio"] = "skipped"
            stage_statuses["normalize"] = "error"
            stage_statuses["generate_provider"] = "error"
            stage_statuses["generate"] = "error"
            if latest_validation is not None:
                stage_statuses["validate"] = latest_validation.status
            else:
                stage_statuses["validate"] = "error"
        else:
            stage_statuses.update({
                "extract_documents": "error",
                "ocr": "not_verified",
                "transcribe_audio": "not_applicable",
                "normalize": "blocked",
                "generate_provider": "blocked",
                "generate": "blocked",
                "validate": "blocked",
            })
        overall_job = "failed"
    elif latest_job.status == "cancelled":
        # Job was cancelled: all stages are skipped
        stage_statuses["build_context"] = "skipped"
        stage_statuses["extract_documents"] = "skipped"
        stage_statuses["ocr"] = "skipped"
        stage_statuses["transcribe_audio"] = "skipped"
        stage_statuses["normalize"] = "skipped"
        stage_statuses["generate_provider"] = "skipped"
        stage_statuses["generate"] = "skipped"
        stage_statuses["validate"] = "skipped"
        overall_job = "cancelled"
    else:
        # queued or running: handled above; this is a safety net
        stage_statuses["build_context"] = "not_started"
        stage_statuses["extract_documents"] = "not_started"
        stage_statuses["ocr"] = "not_started"
        stage_statuses["transcribe_audio"] = "not_started"
        stage_statuses["normalize"] = "not_started"
        stage_statuses["generate_provider"] = "not_started"
        stage_statuses["generate"] = "not_started"
        stage_statuses["validate"] = "not_started"
        overall_job = latest_job.status  # type: ignore[assignment]

    # Provider modes from persisted records.
    provider_modes: dict[str, str] = {}
    if latest_normalization is not None and latest_normalization.provider:
        provider_modes["normalization"] = latest_normalization.provider
    if latest_generation is not None and latest_generation.provider:
        provider_modes["generation"] = latest_generation.provider

    # Validation issues from the validation result linked to this execution.
    validation_issues = []
    validation_can_proceed = False
    warnings: list[str] = []
    errors: list[str] = []
    if latest_validation is not None:
        validation_can_proceed = bool(latest_validation.can_proceed_to_review)
        if latest_validation.issues_detail:
            for issue in latest_validation.issues_detail:
                validation_issues.append({
                    "severity": issue.severity,
                    "field": issue.field,
                    "description": issue.description,
                    "source_references": list(issue.source_references),
                    "section": issue.section,
                })
        if latest_validation.summary:
            warnings.append(latest_validation.summary)
    if latest_normalization is not None:
        if latest_normalization.warnings:
            warnings.extend(latest_normalization.warnings)
        if latest_normalization.errors:
            errors.extend(latest_normalization.errors)
    if latest_job is not None and latest_job.failure_details:
        errors.append(latest_job.failure_details)

    # Determine overall status.
    if latest_job is not None and latest_job.status in ("queued", "running"):
        overall_status: Literal[
            "success", "partial", "empty", "error", "queued", "running", "not_started"
        ] = latest_job.status  # type: ignore[assignment]
    elif latest_job is not None and latest_job.status == "failed":
        overall_status = "error"
    elif latest_generation is None:
        overall_status = "not_started"
    elif latest_validation is None:
        overall_status = latest_generation.status  # type: ignore[assignment]
    else:
        vs = latest_validation.status
        if vs in ("critical", "errors", "warnings", "info_only"):
            overall_status = "partial"
        else:
            overall_status = "success"

    draft_exists = draft_version is not None
    draft_status_val: Literal["draft", "in_review", "approved", "superseded", "finalized"] | None = (
        draft_version.status if draft_version else None  # type: ignore[assignment]
    )
    summary_status = summary.status if summary else None
    pdf_eligible = bool(summary_status in ("approved", "finalized"))

    # Validation findings are clinical attention flags, not workflow
    # permissions. Review eligibility depends on the persisted draft and job.
    execution_valid = latest_job is None or latest_job.status == "completed"
    validation_is_current = _is_validation_current(draft_version, latest_validation)
    can_proceed_to_review = bool(
        draft_exists
        and draft_status_val == "draft"
        and validation_is_current
        and summary_status not in ("approved", "in_review", "finalized")
        and execution_valid
    )
    can_finalize = bool(
        draft_exists
        and draft_status_val in ("draft", "in_review")
        and validation_is_current
        and summary_status not in ("approved", "finalized")
        and execution_valid
    )

    return PipelineStatusResponse(
        encounter_id=encounter_id,
        overall_status=overall_status,
        job_status=overall_job,
        execution_id=execution_id,
        stage_statuses=stage_statuses,
        provider_modes=provider_modes,
        validation_issues=validation_issues,
        validation_status=latest_validation.status if latest_validation is not None else None,
        validation_is_current=validation_is_current,
        validation_can_proceed_to_review=validation_can_proceed,
        warnings=warnings,
        errors=errors,
        draft_exists=draft_exists,
        draft_version_id=draft_version.id if draft_version else None,
        draft_version_number=draft_version.version_number if draft_version else None,
        draft_status=draft_status_val,
        can_proceed_to_doctor_review=can_proceed_to_review,
        can_finalize=can_finalize,
        doctor_review_completed=doctor_review_completed,
        pdf_eligible=pdf_eligible,
    )


@router.post(
    "/encounters/{encounter_id}/ai-summary",
    response_model=PipelineResponse,
    status_code=status.HTTP_200_OK,
    tags=["encounters"],
)
def generate_ai_summary(
    encounter_id: UUID,
    identity: AuthenticatedUser = Depends(get_authenticated_user),
    db: Session = Depends(get_tenant_db),
    orchestrator: PipelineOrchestrator = Depends(get_pipeline_orchestrator),
) -> PipelineResponse:
    """Generate an AI draft discharge summary for an encounter.

    Runs the document extraction, clinical normalization, draft generation,
    and clinical validation pipeline. The generated summary always remains
    in ``draft`` status and requires clinician review before approval.

    This endpoint never auto-approves a summary and never modifies an
    already-approved summary.
    """
    tenant_id = db.info.get("tenant_id") or get_tenant_id_from_db(db, identity.user.id)
    encounter = _get(db, encounter_id, tenant_id)
    patient = db.scalar(
        select(Patient)
        .where(Patient.id == encounter.patient_id, Patient.tenant_id == tenant_id)
        .with_for_update()
    )
    if patient is None:
        raise HTTPException(status_code=404, detail="Patient not found")
    if patient.archived_at is not None:
        raise HTTPException(status_code=409, detail="Archived patients cannot start new AI processing")

    # Never allow pipeline processing to overwrite an approved summary.
    if encounter.summary and encounter.summary.status == "approved":
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="An approved summary cannot be regenerated",
        )

    # Record that AI summary processing has been initiated
    record_event(
        db,
        action="encounter.ai_summary.processing.initiated",
        resource_type="encounter",
        outcome="success",
        actor_user_id=identity.user.id,
        actor_type="user",
        tenant_id=tenant_id,
        resource_id=encounter_id,
        reason_code="processing_initiated",
    )

    # Run the AI pipeline with job lifecycle management.
    # process_encounter_with_job creates/claims a processing job, runs the
    # pipeline, and updates the job status based on the result.
    try:
        result = orchestrator.process_encounter_with_job(
            db=db,
            tenant_id=tenant_id,
            encounter_id=encounter_id,
        )
    except ValueError as ve:
        # The build_encounter_context() raises ValueError when an eligible
        # upload has a pending storage key (incomplete upload lifecycle).
        # Return HTTP 409 Conflict with a clear, actionable message rather
        # than a 500 internal server error.
        if "incomplete storage key" in str(ve).lower():
            record_event(
                db,
                action="encounter.ai_summary.generate",
                resource_type="encounter",
                outcome="failure",
                actor_user_id=identity.user.id,
                actor_type="user",
                tenant_id=tenant_id,
                resource_id=encounter_id,
                reason_code="incomplete_upload",
            )
            db.commit()
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="A document upload is incomplete. Please retry the upload before generating the discharge summary.",
            ) from ve
        # For other ValueErrors, fall through to the general exception handler
        raise
    except Exception as exc:
        record_event(
            db,
            action="encounter.ai_summary.generate",
            resource_type="encounter",
            outcome="failure",
            actor_user_id=identity.user.id,
            actor_type="user",
            tenant_id=tenant_id,
            resource_id=encounter_id,
            reason_code="unexpected_error",
        )
        db.commit()
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="AI pipeline processing failed",
        ) from exc

    record_event(
        db,
        action="encounter.ai_summary.generate",
        resource_type="encounter",
        outcome="success" if result.status != "error" else "failure",
        actor_user_id=identity.user.id,
        actor_type="user",
        tenant_id=tenant_id,
        resource_id=encounter_id,
        reason_code=result.status,
    )
    db.commit()

    return map_pipeline_result(result)


@router.post(
    "/encounters/{encounter_id}/doctor-review",
    response_model=EncounterResponse,
    tags=["encounters"],
)
def initiate_doctor_review(
    encounter_id: UUID,
    execution_id: UUID | None = Query(default=None),
    draft_version_id: UUID | None = Query(default=None),
    identity: AuthenticatedUser = Depends(get_authenticated_user),
    db: Session = Depends(get_tenant_db),
) -> EncounterResponse:
    """Initiate doctor review for an encounter's discharge summary.

    Sets the summary status to 'in_review' and creates a pending doctor
    review record. Only draft summaries can be sent to review.
    """
    tenant_id = db.info.get("tenant_id") or get_tenant_id_from_db(db, identity.user.id)
    membership = require_tenant_membership(
        db, identity, tenant_id, allowed_roles={"doctor", "medical_staff", "hospital_admin"}
    )
    encounter = _get(db, encounter_id, tenant_id)
    db.execute(
        select(Encounter.id)
        .where(Encounter.id == encounter_id, Encounter.tenant_id == tenant_id)
        .with_for_update()
    )

    summary = encounter.summary
    if summary is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="No discharge summary found for this encounter",
        )
    if summary.status not in ("draft", "in_review"):
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Only draft summaries can be sent to doctor review",
        )

    version_query = select(DraftVersion).where(
        DraftVersion.tenant_id == tenant_id,
        DraftVersion.encounter_id == encounter_id,
    )
    if execution_id is not None:
        version_query = version_query.join(
            GenerationRun, DraftVersion.generation_id == GenerationRun.id
        ).where(
            GenerationRun.tenant_id == tenant_id,
            GenerationRun.encounter_id == encounter_id,
            GenerationRun.execution_id == execution_id,
        )
    if draft_version_id is not None:
        version_query = version_query.where(DraftVersion.id == draft_version_id)
    latest_version = db.scalar(version_query.order_by(DraftVersion.version_number.desc()).limit(1))
    if latest_version is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="No draft version found for this encounter",
        )

    content = latest_version.content if isinstance(latest_version.content, dict) else {}
    sections = content.get("sections")
    has_reviewable_content = bool(
        content.get("status") == "draft"
        and content.get("requires_clinician_review") is True
        and isinstance(sections, dict)
        and any(isinstance(section, dict) and str(section.get("text", "")).strip() for section in sections.values())
    )
    validation = db.scalar(select(ValidationResult).where(
        ValidationResult.tenant_id == tenant_id,
        ValidationResult.encounter_id == encounter_id,
        ValidationResult.generation_run_id == latest_version.generation_id,
    ))
    if not has_reviewable_content or validation is None:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="This draft is not available for doctor review")
    if not _is_validation_current(latest_version, validation):
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Clinical validation is out of date for this draft. Re-run clinical validation before starting doctor review.",
        )

    existing_reviews = db.scalars(select(DoctorReview).where(
        DoctorReview.tenant_id == tenant_id,
        DoctorReview.encounter_id == encounter_id,
        DoctorReview.draft_version_id == latest_version.id,
    ).order_by(DoctorReview.reviewed_at.desc())).all()
    if summary.status == "in_review":
        if not existing_reviews:
            raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="Review is already in progress for another draft")
        if latest_version.status == "draft":
            latest_version.status = "in_review"
            db.commit()
        return _response(encounter, db.get(Patient, encounter.patient_id))
    if latest_version.status not in ("draft", "in_review"):
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="Only a draft version can be sent to doctor review")

    # Create one pending review record for this version. Retrying after a
    # successful initiation returns the existing in-review state above.
    review = DoctorReview(
        tenant_id=tenant_id,
        encounter_id=encounter_id,
        draft_version_id=latest_version.id,
        reviewer_user_id=identity.user.id,
        decision="requested_changes",  # Initial state: review requested
        comments=None,
    )
    db.add(review)

    # Update summary status to in_review
    summary.status = "in_review"
    latest_version.status = "in_review"
    summary.updated_by_user_id = identity.user.id

    record_event(
        db,
        action="encounter.doctor_review.initiated",
        resource_type="encounter",
        outcome="success",
        actor_user_id=identity.user.id,
        actor_type="user",
        tenant_id=tenant_id,
        resource_id=encounter_id,
        reason_code="review_initiated",
    )
    db.commit()
    db.refresh(encounter)
    return _response(encounter, db.get(Patient, encounter.patient_id))


@router.patch(
    "/encounters/{encounter_id}/doctor-review",
    response_model=EncounterResponse,
    tags=["encounters"],
)
def decide_doctor_review(
    encounter_id: UUID,
    payload: DoctorReviewDecisionRequest,
    execution_id: UUID | None = Query(default=None),
    draft_version_id: UUID | None = Query(default=None),
    identity: AuthenticatedUser = Depends(get_authenticated_user),
    db: Session = Depends(get_tenant_db),
) -> EncounterResponse:
    """Record a doctor's review decision for an encounter's discharge summary.

    Decision must be one of: 'approved', 'rejected', 'requested_changes'.
    Approved summaries cannot be regenerated or edited.
    """
    decision = payload.decision
    comments = payload.comments
    tenant_id = db.info.get("tenant_id") or get_tenant_id_from_db(db, identity.user.id)
    membership = require_tenant_membership(
        db, identity, tenant_id, allowed_roles={"doctor", "medical_staff", "hospital_admin"}
    )
    encounter = _get(db, encounter_id, tenant_id)
    db.execute(
        select(Encounter.id)
        .where(Encounter.id == encounter_id, Encounter.tenant_id == tenant_id)
        .with_for_update()
    )

    summary = encounter.summary
    if summary is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="No discharge summary found for this encounter",
        )
    if summary.status != "in_review":
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Summary is not in review state",
        )

    if decision not in ("approved", "rejected", "requested_changes"):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Decision must be 'approved', 'rejected', or 'requested_changes'",
        )

    review_query = select(DoctorReview).where(
        DoctorReview.tenant_id == tenant_id,
        DoctorReview.encounter_id == encounter_id,
    )
    if draft_version_id is not None:
        review_query = review_query.where(DoctorReview.draft_version_id == draft_version_id)
    if execution_id is not None:
        review_query = review_query.join(
            DraftVersion, DoctorReview.draft_version_id == DraftVersion.id
        ).join(GenerationRun, DraftVersion.generation_id == GenerationRun.id).where(
            DraftVersion.tenant_id == tenant_id,
            DraftVersion.encounter_id == encounter_id,
            GenerationRun.tenant_id == tenant_id,
            GenerationRun.encounter_id == encounter_id,
            GenerationRun.execution_id == execution_id,
        )
    review = db.scalar(review_query.order_by(DoctorReview.reviewed_at.desc()).limit(1).with_for_update())
    if review is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="No doctor review found for this encounter",
        )

    reviewed_version = db.scalar(select(DraftVersion).where(
        DraftVersion.id == review.draft_version_id,
        DraftVersion.tenant_id == tenant_id,
        DraftVersion.encounter_id == encounter_id,
    ).with_for_update())
    if reviewed_version is None or (draft_version_id is not None and reviewed_version.id != draft_version_id):
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="No doctor review found for this draft")
    if execution_id is not None:
        matching_execution = db.scalar(select(GenerationRun.id).where(
            GenerationRun.id == reviewed_version.generation_id,
            GenerationRun.tenant_id == tenant_id,
            GenerationRun.encounter_id == encounter_id,
            GenerationRun.execution_id == execution_id,
        ))
        if matching_execution is None:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="No doctor review found for this draft")
    current_version = db.scalar(
        select(DraftVersion)
        .where(
            DraftVersion.tenant_id == tenant_id,
            DraftVersion.encounter_id == encounter_id,
            DraftVersion.status.in_(("draft", "in_review")),
        )
        .order_by(DraftVersion.version_number.desc())
        .limit(1)
    )
    if current_version is None or current_version.id != reviewed_version.id:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="The reviewed draft version is no longer current",
        )
    if payload.expected_content_revision is None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Reload the reviewed draft before recording a decision",
        )
    if reviewed_version.content_revision != payload.expected_content_revision:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="The reviewed draft content changed before the decision",
        )
    validation = db.scalar(select(ValidationResult).where(
        ValidationResult.tenant_id == tenant_id,
        ValidationResult.encounter_id == encounter_id,
        ValidationResult.generation_run_id == reviewed_version.generation_id,
    ))
    findings = validation_findings(db, validation) if validation is not None else []
    blocking_findings = blocking_validation_findings(findings)
    if decision == "approved" and validation is None:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="Validation results are unavailable for this draft")
    if decision == "approved" and not _is_validation_current(reviewed_version, validation):
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Clinical validation is out of date for this draft. Re-run clinical validation before approval.",
        )
    if decision == "approved" and blocking_findings and not payload.acknowledge_unresolved_findings:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Explicitly acknowledge the unresolved clinical findings before approving this draft",
        )

    # Update review decision
    review.decision = decision
    review.comments = approval_comments(findings, comments) if decision == "approved" else comments

    # Update summary status based on decision
    if decision == "approved":
        summary.status = "approved"
        reviewed_version.status = "approved"
        reviewed_version.approved_by_user_id = identity.user.id
        reviewed_version.approved_at = datetime.now(timezone.utc)
    elif decision == "rejected":
        # Rejection returns the draft to 'draft' for clinician rework. The
        # decision='rejected' audit record is preserved in doctor_reviews.
        # 'rejected' is not a valid discharge_summary.status (CK constraint),
        # so it must not be written there.
        summary.status = "draft"
        reviewed_version.status = "draft"
    else:
        summary.status = "draft"
        reviewed_version.status = "draft"
    summary.updated_by_user_id = identity.user.id

    record_event(
        db,
        action=f"encounter.doctor_review.{decision}",
        resource_type="encounter",
        outcome="success",
        actor_user_id=identity.user.id,
        actor_type="user",
        tenant_id=tenant_id,
        resource_id=encounter_id,
        reason_code=(
            "approved_with_unresolved_findings"
            if decision == "approved" and findings
            else decision
        ),
        previous_status="in_review",
        new_status=summary.status,
    )
    db.commit()
    db.refresh(encounter)
    return _response(
        encounter,
        db.get(Patient, encounter.patient_id),
        draft_version_id=reviewed_version.id,
    )


@router.post(
    "/encounters/{encounter_id}/finalize",
    response_model=EncounterResponse,
    tags=["encounters"],
)
def finalize_summary(
    encounter_id: UUID,
    payload: FinalizeRequest,
    identity: AuthenticatedUser = Depends(get_authenticated_user),
    db: Session = Depends(get_tenant_db),
) -> EncounterResponse:
    """Finalize a draft discharge summary and mark it ready for PDF generation.

    Finalization is distinct from doctor approval: it records that an
    appropriately authorized hospital user has confirmed the draft and
    requested PDF generation. It does not record a doctor identity or a
    doctor approval decision, so no false doctor approval is ever created.

    Authorized roles: doctor, medical_staff, hospital_admin (any active member
    of the owning tenant). Tenant isolation and ownership checks are enforced.
    Blocking ERROR/CRITICAL clinical findings require explicit acknowledgment.
    """
    tenant_id = db.info.get("tenant_id") or get_tenant_id_from_db(db, identity.user.id)
    membership = require_tenant_membership(
        db, identity, tenant_id, allowed_roles={"doctor", "medical_staff", "hospital_admin"}
    )
    encounter = _get(db, encounter_id, tenant_id)
    db.execute(
        select(Encounter.id)
        .where(Encounter.id == encounter_id, Encounter.tenant_id == tenant_id)
        .with_for_update()
    )

    summary = encounter.summary
    if summary is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="No discharge summary found for this encounter",
        )
    # Idempotent retries must refer to the same finalized version and revision.
    if summary.status == "finalized":
        finalized_version = db.scalar(
            select(DraftVersion)
            .where(
                DraftVersion.id == payload.draft_version_id,
                DraftVersion.tenant_id == tenant_id,
                DraftVersion.encounter_id == encounter_id,
                DraftVersion.status == "finalized",
            )
            .with_for_update()
        )
        current_finalized_version = db.scalar(
            select(DraftVersion)
            .where(
                DraftVersion.tenant_id == tenant_id,
                DraftVersion.encounter_id == encounter_id,
                DraftVersion.status == "finalized",
            )
            .order_by(DraftVersion.version_number.desc())
            .limit(1)
        )
        if (
            finalized_version is None
            or current_finalized_version is None
            or current_finalized_version.id != finalized_version.id
        ):
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="The reviewed draft version is no longer current",
            )
        if finalized_version.content_revision != payload.expected_content_revision:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="The reviewed draft content changed before finalization",
            )
        return _response(
            encounter,
            db.get(Patient, encounter.patient_id),
            draft_version_id=finalized_version.id,
        )
    if summary.status not in ("draft", "in_review"):
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Only draft or in-review summaries can be finalized",
        )

    version_query = select(DraftVersion).where(
        DraftVersion.tenant_id == tenant_id,
        DraftVersion.encounter_id == encounter_id,
        DraftVersion.status.in_(("draft", "in_review")),
    ).order_by(DraftVersion.version_number.desc()).limit(1)
    latest_version = db.scalar(version_query.with_for_update())
    if latest_version is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="No draft version found for this encounter",
        )
    if latest_version.id != payload.draft_version_id:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="The reviewed draft version is no longer current",
        )
    if latest_version.content_revision != payload.expected_content_revision:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="The reviewed draft content changed before finalization",
        )

    generation_run = db.scalar(select(GenerationRun).where(
        GenerationRun.id == latest_version.generation_id,
        GenerationRun.tenant_id == tenant_id,
        GenerationRun.encounter_id == encounter_id,
    ))
    validation = db.scalar(select(ValidationResult).where(
        ValidationResult.tenant_id == tenant_id,
        ValidationResult.encounter_id == encounter_id,
        ValidationResult.generation_run_id == latest_version.generation_id,
    ))
    findings = validation_findings(db, validation) if validation is not None else []
    blocking_findings = blocking_validation_findings(findings)
    if validation is None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Validation results are unavailable for this draft",
        )
    if not _is_validation_current(latest_version, validation):
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Clinical validation is out of date for this draft. Re-run clinical validation before finalizing.",
        )
    if blocking_findings and not payload.acknowledge_unresolved_findings:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Explicitly acknowledge the unresolved clinical findings before finalizing this draft",
        )

    # Idempotency: do not finalize an already-finalized or approved draft.
    previous_summary_status = summary.status
    summary.status = "finalized"
    summary.updated_by_user_id = identity.user.id
    latest_version.status = "finalized"
    latest_version.finalized_by_user_id = identity.user.id
    latest_version.finalized_at = datetime.now(timezone.utc)

    reason_code = "clinical_findings_acknowledged" if blocking_findings else "finalized"
    record_event(
        db,
        action="encounter.summary.finalized",
        resource_type="encounter",
        outcome="success",
        actor_user_id=identity.user.id,
        actor_type="user",
        tenant_id=tenant_id,
        resource_id=encounter_id,
        reason_code=reason_code,
        previous_status=previous_summary_status,
        new_status="finalized",
    )
    db.commit()
    db.refresh(encounter)
    return _response(
        encounter,
        db.get(Patient, encounter.patient_id),
        draft_version_id=latest_version.id,
    )


@router.get(
    "/encounters/{encounter_id}/draft",
    response_model=DraftDetailsResponse,
    tags=["encounters"],
)
def get_draft_details(
    encounter_id: UUID,
    execution_id: UUID | None = None,
    draft_version_id: UUID | None = None,
    identity: AuthenticatedUser = Depends(get_authenticated_user),
    db: Session = Depends(get_tenant_db),
) -> DraftDetailsResponse:
    """Retrieve draft details for doctor review.

    Returns draft sections, validation issues, missing information and
    source references for the latest draft version of an encounter.
    """
    tenant_id = db.info.get("tenant_id") or get_tenant_id_from_db(db, identity.user.id)
    encounter = _get(db, encounter_id, tenant_id)

    summary = encounter.summary
    if summary is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="No discharge summary found for this encounter",
        )

    # Resolve an explicitly requested execution through its GenerationRun.
    # The tenant and encounter predicates make mismatches indistinguishable
    # from missing drafts and keep the endpoint safe under both RLS and SQLite.
    version_query = select(DraftVersion).where(
        DraftVersion.tenant_id == tenant_id,
        DraftVersion.encounter_id == encounter_id,
    )
    if execution_id is not None:
        version_query = version_query.join(
            GenerationRun, DraftVersion.generation_id == GenerationRun.id
        ).where(
            GenerationRun.tenant_id == tenant_id,
            GenerationRun.encounter_id == encounter_id,
            GenerationRun.execution_id == execution_id,
        )
    if draft_version_id is not None:
        version_query = version_query.where(DraftVersion.id == draft_version_id)
    latest_version = db.scalar(
        version_query.order_by(DraftVersion.version_number.desc()).limit(1)
    )
    if latest_version is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="No draft version found for this encounter",
        )

    # Find the latest validation result
    generation_run = db.scalar(select(GenerationRun).where(
        GenerationRun.id == latest_version.generation_id,
        GenerationRun.tenant_id == tenant_id,
        GenerationRun.encounter_id == encounter_id,
    ))
    validation_result = db.scalar(
        select(ValidationResult)
        .where(
            ValidationResult.encounter_id == encounter_id,
            ValidationResult.tenant_id == tenant_id,
            ValidationResult.generation_run_id == latest_version.generation_id,
        )
        .order_by(ValidationResult.created_at.desc())
        .limit(1)
    )

    # Build sections from draft version content
    content = latest_version.content or {}
    sections = content.get("sections", {}) if isinstance(content, dict) else {}

    section_responses = {}
    for key, section_data in sections.items():
        if isinstance(section_data, dict):
            section_responses[key] = DraftSectionEditResponse(
                section_key=key,
                text=section_data.get("text", ""),
                source_references=list(section_data.get("source_references", [])),
                evidence_references=section_data.get("evidence_references", []),
                missing_information=list(section_data.get("missing_information", [])),
                conflicts=list(section_data.get("conflicts", [])),
            )

    validation_issues = []
    if validation_result is not None:
        for issue in validation_result.issues_detail:
            validation_issues.append({
                "severity": issue.severity,
                "field": issue.field,
                "description": issue.description,
                "source_references": list(issue.source_references),
                "section": issue.section,
            })
    draft_warnings = list(content.get("global_warnings", [])) if isinstance(content, dict) else []
    if (
        validation_result is not None
        and validation_result.status in ("warnings", "info_only")
        and validation_result.summary
    ):
        draft_warnings.append(validation_result.summary)

    return DraftDetailsResponse(
        encounter_id=encounter_id,
        draft_version_id=latest_version.id,
        execution_id=generation_run.execution_id if generation_run else None,
        summary_status=summary.status,
        version_number=latest_version.version_number,
        content_revision=latest_version.content_revision,
        sections=section_responses,
        validation_issues=validation_issues,
        validation_status=validation_result.status if validation_result is not None else None,
        validation_summary=validation_result.summary if validation_result is not None else None,
        validation_is_current=_is_validation_current(latest_version, validation_result),
        warnings=list(dict.fromkeys(draft_warnings)),
        missing_information=list(content.get("missing_information", [])) if isinstance(content, dict) else [],
        conflicts=list(content.get("conflicts", [])) if isinstance(content, dict) else [],
        requires_clinician_review=True,
    )


@router.patch(
    "/encounters/{encounter_id}/draft/sections/{section_key}",
    response_model=DraftSectionUpdateResponse,
    tags=["encounters"],
)
def edit_draft_section(
    encounter_id: UUID,
    section_key: str,
    payload: DraftSectionEditRequest,
    identity: AuthenticatedUser = Depends(get_authenticated_user),
    db: Session = Depends(get_tenant_db),
) -> DraftSectionUpdateResponse:
    """Edit a single draft section's text.

    Only drafts in 'draft' or 'in_review' status can be edited.
    Approved summaries are immutable.
    """
    tenant_id = db.info.get("tenant_id") or get_tenant_id_from_db(db, identity.user.id)
    require_tenant_membership(
        db, identity, tenant_id, allowed_roles={"doctor", "medical_staff", "hospital_admin"}
    )
    encounter = _get(db, encounter_id, tenant_id)
    db.execute(
        select(Encounter.id)
        .where(Encounter.id == encounter_id, Encounter.tenant_id == tenant_id)
        .with_for_update()
    )

    summary = encounter.summary
    if summary is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="No discharge summary found for this encounter",
        )
    if summary.status not in ("draft", "in_review"):
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Only draft or in_review summaries can be edited",
        )

    # Lock and verify the exact version the clinician reviewed.
    latest_version = db.scalar(
        select(DraftVersion)
        .where(
            DraftVersion.id == payload.draft_version_id,
            DraftVersion.tenant_id == tenant_id,
            DraftVersion.encounter_id == encounter_id,
        )
        .with_for_update()
    )
    if latest_version is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="No draft version found for this encounter",
        )
    current_version = db.scalar(
        select(DraftVersion)
        .where(
            DraftVersion.tenant_id == tenant_id,
            DraftVersion.encounter_id == encounter_id,
            DraftVersion.status.in_(("draft", "in_review")),
        )
        .order_by(DraftVersion.version_number.desc())
        .limit(1)
    )
    if (
        latest_version.status not in ("draft", "in_review")
        or current_version is None
        or current_version.id != latest_version.id
    ):
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="The reviewed draft version is no longer current",
        )
    if latest_version.content_revision != payload.expected_content_revision:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="The draft changed since it was loaded. Reload before saving",
        )

    # Update the section content
    content = latest_version.content or {}
    sections = content.get("sections", {}) if isinstance(content, dict) else {}

    if section_key not in sections:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Section '{section_key}' not found in draft",
        )

    # Update the section
    section = sections.get(section_key)
    if not isinstance(section, dict):
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="The requested draft section is no longer editable",
        )
    section["text"] = payload.text

    # Update the draft version content
    latest_version.content = dict(content)
    flag_modified(latest_version, "content")
    latest_version.content_revision += 1
    db.add(latest_version)

    record_event(
        db,
        action="encounter.doctor_review.draft.edited",
        resource_type="encounter",
        outcome="success",
        actor_user_id=identity.user.id,
        actor_type="user",
        tenant_id=tenant_id,
        resource_id=encounter_id,
        reason_code="section_edited",
        previous_status=summary.status,
        new_status=summary.status,
    )
    db.commit()
    db.refresh(latest_version)

    updated_section = sections[section_key]
    return DraftSectionUpdateResponse(
        encounter_id=encounter_id,
        section_key=section_key,
        text=updated_section.get("text", ""),
        source_references=list(updated_section.get("source_references", [])),
        missing_information=list(updated_section.get("missing_information", [])),
        conflicts=list(updated_section.get("conflicts", [])),
        draft_version_id=latest_version.id,
        content_revision=latest_version.content_revision,
    )


@router.post(
    "/encounters/{encounter_id}/validate",
    response_model=ClinicalValidationResponse,
    tags=["encounters"],
)
def validate_encounter_draft(
    encounter_id: UUID,
    execution_id: UUID | None = Query(default=None),
    draft_version_id: UUID | None = Query(default=None),
    force: bool = Query(default=False),
    identity: AuthenticatedUser = Depends(get_authenticated_user),
    db: Session = Depends(get_tenant_db),
) -> ClinicalValidationResponse:
    """Explicitly run deterministic clinical validation for an encounter draft.

    Reuses ValidationService without external AI calls. Avoids duplicate
    execution when validation is already current for the unchanged draft
    revision unless force=true.
    """
    tenant_id = db.info.get("tenant_id") or get_tenant_id_from_db(db, identity.user.id)
    require_tenant_membership(
        db, identity, tenant_id, allowed_roles={"doctor", "medical_staff", "hospital_admin"}
    )
    encounter = _get(db, encounter_id, tenant_id)
    if encounter.summary is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="No discharge summary found for this encounter",
        )

    version_query = select(DraftVersion).where(
        DraftVersion.tenant_id == tenant_id,
        DraftVersion.encounter_id == encounter_id,
    )
    if execution_id is not None:
        version_query = version_query.join(
            GenerationRun, DraftVersion.generation_id == GenerationRun.id
        ).where(
            GenerationRun.tenant_id == tenant_id,
            GenerationRun.encounter_id == encounter_id,
            GenerationRun.execution_id == execution_id,
        )
    if draft_version_id is not None:
        version_query = version_query.where(DraftVersion.id == draft_version_id)
    latest_version = db.scalar(
        version_query.order_by(DraftVersion.version_number.desc()).limit(1)
    )
    if latest_version is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="No draft version found for this encounter",
        )

    existing_validation = db.scalar(
        select(ValidationResult)
        .where(
            ValidationResult.tenant_id == tenant_id,
            ValidationResult.encounter_id == encounter_id,
            ValidationResult.generation_run_id == latest_version.generation_id,
        )
        .order_by(ValidationResult.created_at.desc())
        .limit(1)
    )

    if _is_validation_current(latest_version, existing_validation) and not force:
        assert existing_validation is not None
        issues_payload = [
            {
                "severity": issue.severity,
                "field": issue.field,
                "description": issue.description,
                "source_references": list(issue.source_references),
                "section": issue.section,
            }
            for issue in existing_validation.issues_detail
        ]
        return ClinicalValidationResponse(
            encounter_id=encounter_id,
            draft_version_id=latest_version.id,
            generation_run_id=latest_version.generation_id,
            content_revision=latest_version.content_revision,
            status=existing_validation.status,  # type: ignore[arg-type]
            can_proceed_to_review=bool(existing_validation.can_proceed_to_review),
            summary=existing_validation.summary,
            issues=issues_payload,
            executed=False,
            already_current=True,
        )

    generation_run = db.scalar(
        select(GenerationRun).where(
            GenerationRun.id == latest_version.generation_id,
            GenerationRun.tenant_id == tenant_id,
            GenerationRun.encounter_id == encounter_id,
        )
    )
    norm_query = select(NormalizationRun).where(
        NormalizationRun.tenant_id == tenant_id,
        NormalizationRun.encounter_id == encounter_id,
    )
    if generation_run is not None and generation_run.execution_id is not None:
        norm_run = db.scalar(
            norm_query.where(NormalizationRun.execution_id == generation_run.execution_id)
            .order_by(NormalizationRun.created_at.desc())
            .limit(1)
        )
    else:
        norm_run = db.scalar(norm_query.order_by(NormalizationRun.created_at.desc()).limit(1))

    if norm_run is not None and isinstance(norm_run.normalized_data, dict):
        norm_data = NormalizedClinicalData.model_validate(norm_run.normalized_data)
        norm_result = NormalizationResult(
            encounter_id=encounter_id,
            status=norm_run.status,  # type: ignore[arg-type]
            data=norm_data,
            warnings=list(norm_run.warnings or []),
            errors=list(norm_run.errors or []),
            provider=norm_run.provider,
            model=norm_run.model,
        )
    else:
        norm_result = NormalizationResult(
            encounter_id=encounter_id,
            status="empty",
            data=NormalizedClinicalData(encounter_id=encounter_id),
            provider="deterministic",
            model="empty-validation-fallback",
        )

    content = dict(latest_version.content) if isinstance(latest_version.content, dict) else {}
    raw_sections = content.get("sections") if isinstance(content.get("sections"), dict) else {}
    sections_dict: dict[str, DraftSection] = {}
    for sec_key, sec_val in raw_sections.items():
        if isinstance(sec_val, dict):
            sections_dict[sec_key] = DraftSection(
                text=str(sec_val.get("text", "")),
                source_references=list(sec_val.get("source_references", [])),
                missing_information=list(sec_val.get("missing_information", [])),
                conflicts=list(sec_val.get("conflicts", [])),
            )
    draft_obj = StructuredDischargeDraft(
        schema_version=str(content.get("schema_version", "1.0")),
        status="draft",
        sections=sections_dict,
        global_warnings=list(content.get("global_warnings", [])),
        requires_clinician_review=True,
    )
    gen_result = GenerationResult(
        draft=draft_obj,
        provider=generation_run.provider if generation_run else "deterministic",
        model=generation_run.model if generation_run else None,
    )

    validation_service = get_validation_service()
    val_result = validation_service.validate(norm_result, gen_result)

    persisted_vr = save_validation_result(
        db=db,
        tenant_id=tenant_id,
        encounter_id=encounter_id,
        generation_run_id=latest_version.generation_id,
        result=val_result,
    )

    content["validated_content_revision"] = latest_version.content_revision
    latest_version.content = content
    flag_modified(latest_version, "content")
    db.add(latest_version)

    record_event(
        db,
        action="encounter.validation.executed",
        resource_type="encounter",
        outcome="success",
        actor_user_id=identity.user.id,
        actor_type="user",
        tenant_id=tenant_id,
        resource_id=encounter_id,
        reason_code=val_result.status,
    )
    db.commit()
    db.refresh(persisted_vr)

    issues_payload = [
        {
            "severity": issue.severity,
            "field": issue.field,
            "description": issue.description,
            "source_references": list(issue.source_references),
            "section": issue.section,
        }
        for issue in val_result.issues
    ]
    return ClinicalValidationResponse(
        encounter_id=encounter_id,
        draft_version_id=latest_version.id,
        generation_run_id=latest_version.generation_id,
        content_revision=latest_version.content_revision,
        status=persisted_vr.status,  # type: ignore[arg-type]
        can_proceed_to_review=bool(persisted_vr.can_proceed_to_review),
        summary=persisted_vr.summary,
        issues=issues_payload,
        executed=True,
        already_current=False,
    )


@router.post(
    "/encounters/{encounter_id}/pdf/generate",
    response_model=PDFGenerationResponse,
    tags=["encounters"],
)
def generate_pdf(
    encounter_id: UUID,
    identity: AuthenticatedUser = Depends(get_authenticated_user),
    db: Session = Depends(get_tenant_db),
    draft_version_id: UUID = Query(...),
) -> PDFGenerationResponse:
    """Generate a PDF from an approved draft version.

    Only approved summaries can generate a PDF.
    """
    tenant_id = db.info.get("tenant_id") or get_tenant_id_from_db(db, identity.user.id)
    encounter = _get(db, encounter_id, tenant_id)

    summary = encounter.summary
    if summary is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="No discharge summary found for this encounter",
        )
    if summary.status not in ("approved", "finalized"):
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Only approved or finalized summaries can generate a PDF",
        )

    version_query = select(DraftVersion).where(
        DraftVersion.tenant_id == tenant_id,
        DraftVersion.encounter_id == encounter_id,
        DraftVersion.status.in_(("approved", "finalized")),
    )
    if draft_version_id is not None:
        version_query = version_query.where(DraftVersion.id == draft_version_id)
    latest_version = db.scalar(version_query.order_by(DraftVersion.version_number.desc()).limit(1).with_for_update())
    if latest_version is None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="No matching approved draft version found for this encounter",
        )
    expected_version_status = "finalized" if summary.status == "finalized" else "approved"
    current_version_id = db.scalar(
        select(DraftVersion.id)
        .where(
            DraftVersion.tenant_id == tenant_id,
            DraftVersion.encounter_id == encounter_id,
            DraftVersion.status == expected_version_status,
        )
        .order_by(DraftVersion.version_number.desc())
        .limit(1)
    )
    if latest_version.status != expected_version_status or current_version_id != latest_version.id:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="The requested draft version is no longer the current approved version",
        )

    draft_content = latest_version.content if isinstance(latest_version.content, dict) else {}
    draft_sections = draft_content.get("sections")
    is_finalized = summary.status == "finalized"
    if is_finalized:
        if (
            latest_version.finalized_by_user_id is None
            or latest_version.finalized_at is None
            or draft_content.get("status") != "draft"
            or draft_content.get("requires_clinician_review") is not True
            or not isinstance(draft_sections, dict)
            or not any(isinstance(section, dict) and str(section.get("text", "")).strip() for section in draft_sections.values())
        ):
            raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="Finalized draft content is incomplete")
    else:
        if (
            latest_version.approved_by_user_id is None
            or latest_version.approved_at is None
            or draft_content.get("status") != "draft"
            or draft_content.get("requires_clinician_review") is not True
            or not isinstance(draft_sections, dict)
            or not any(isinstance(section, dict) and str(section.get("text", "")).strip() for section in draft_sections.values())
        ):
            raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="Approved draft content is incomplete")
    validation = db.scalar(select(ValidationResult).where(
        ValidationResult.tenant_id == tenant_id,
        ValidationResult.encounter_id == encounter_id,
        ValidationResult.generation_run_id == latest_version.generation_id,
    ))
    findings = validation_findings(db, validation) if validation is not None else []
    blocking_findings = blocking_validation_findings(findings)
    if validation is None or not _is_validation_current(latest_version, validation):
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Current clinical validation is required before PDF generation. Re-run validation and complete doctor approval again if the draft changed.",
        )
    if is_finalized:
        finalization = db.scalar(select(AuditEvent).where(
            AuditEvent.tenant_id == tenant_id,
            AuditEvent.resource_id == encounter_id,
            AuditEvent.action == "encounter.summary.finalized",
            AuditEvent.outcome == "success",
        ).order_by(AuditEvent.created_at.desc()).limit(1))
        ack_ok = (not blocking_findings) or (
            finalization is not None and finalization.reason_code == "clinical_findings_acknowledged"
        )
        if validation is None or finalization is None or not ack_ok:
            raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="Finalization or clinical acknowledgment could not be verified")
    else:
        approval_review = db.scalar(select(DoctorReview).where(
            DoctorReview.tenant_id == tenant_id,
            DoctorReview.encounter_id == encounter_id,
            DoctorReview.draft_version_id == latest_version.id,
            DoctorReview.decision == "approved",
            DoctorReview.reviewer_user_id == latest_version.approved_by_user_id,
        ))
        if (
            validation is None
            or approval_review is None
            or (blocking_findings and not acknowledged_findings(approval_review))
        ):
            raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="Draft approval or clinical acknowledgment could not be verified")

    # Check if a completed PDF already exists
    existing_pdf = db.scalar(
        select(GeneratedPDF)
        .where(
            GeneratedPDF.tenant_id == tenant_id,
            GeneratedPDF.encounter_id == encounter_id,
            GeneratedPDF.draft_version_id == latest_version.id,
        )
        .order_by(GeneratedPDF.created_at.desc())
        .limit(1)
        .with_for_update()
    )
    if existing_pdf is not None and existing_pdf.status == "completed":
        try:
            existing_download_url = get_pdf_download_url(existing_pdf.storage_key, tenant_id)
        except StorageUnavailable as exc:
            raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail="Private PDF download is temporarily unavailable") from exc
        return PDFGenerationResponse(
            encounter_id=encounter_id,
            draft_version_id=latest_version.id,
            status="completed",
            generation_date=existing_pdf.generation_date,
            download_url=existing_download_url,
        )

    pdf_record = existing_pdf
    if pdf_record is None:
        pdf_record = GeneratedPDF(
            tenant_id=tenant_id,
            encounter_id=encounter_id,
            draft_version_id=latest_version.id,
            storage_key=f"generated-pdfs/{tenant_id}/{encounter_id}/versions/{latest_version.id}",
            status="pending",
        )
        db.add(pdf_record)
    else:
        pdf_record.status = "pending"
        pdf_record.failure_reason = None
    pdf_record.generation_attempts = (pdf_record.generation_attempts or 0) + 1
    db.commit()

    record_event(
        db,
        action="encounter.pdf.generation.initiated",
        resource_type="encounter",
        outcome="success",
        actor_user_id=identity.user.id,
        actor_type="user",
        tenant_id=tenant_id,
        resource_id=encounter_id,
        reason_code="generation_started",
    )
    db.commit()

    try:
        generate_discharge_summary_pdf(
            db_session=db,
            encounter=encounter,
            draft_version=latest_version,
            generated_pdf=pdf_record,
        )
        db.commit()
        db.refresh(pdf_record)
    except Exception as exc:
        db.rollback()
        pdf_record = db.get(GeneratedPDF, pdf_record.id)
        detail_msg = str(exc).strip() or "PDF generation or private storage failed."
        pdf_record.status = "failed"
        pdf_record.failure_reason = detail_msg[:500]
        db.commit()
        record_event(
            db,
            action="encounter.pdf.generated",
            resource_type="encounter",
            outcome="failure",
            actor_user_id=identity.user.id,
            actor_type="user",
            tenant_id=tenant_id,
            resource_id=encounter_id,
            reason_code="generation_or_storage_failed",
        )
        db.commit()
        return PDFGenerationResponse(
            encounter_id=encounter_id,
            draft_version_id=latest_version.id,
            status="failed",
            failure_reason=pdf_record.failure_reason,
        )

    record_event(
        db,
        action="encounter.pdf.generated",
        resource_type="encounter",
        outcome="success",
        actor_user_id=identity.user.id,
        actor_type="user",
        tenant_id=tenant_id,
        resource_id=encounter_id,
        reason_code="pdf_generated",
    )
    db.commit()

    try:
        download_url = get_pdf_download_url(pdf_record.storage_key, tenant_id)
    except StorageUnavailable as exc:
        raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail="PDF was stored but a private download URL could not be prepared") from exc

    return PDFGenerationResponse(
        encounter_id=encounter_id,
        draft_version_id=latest_version.id,
        status="completed",
        generation_date=pdf_record.generation_date,
        download_url=download_url,
    )


@router.get(
    "/encounters/{encounter_id}/pdf/download",
    response_model=PDFDownloadResponse,
    tags=["encounters"],
)
def download_pdf(
    encounter_id: UUID,
    identity: AuthenticatedUser = Depends(get_authenticated_user),
    db: Session = Depends(get_tenant_db),
    draft_version_id: UUID = Query(...),
    inline: bool = Query(False),
) -> PDFDownloadResponse:
    """Get a secure download URL for the approved PDF.

    Only approved summaries with a completed PDF can be downloaded.
    """
    tenant_id = db.info.get("tenant_id") or get_tenant_id_from_db(db, identity.user.id)
    encounter = _get(db, encounter_id, tenant_id)

    summary = encounter.summary
    if summary is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="No discharge summary found for this encounter",
        )
    if summary.status not in ("approved", "finalized"):
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Only approved or finalized summaries have a PDF available",
        )

    pdf_query = select(GeneratedPDF).join(
        DraftVersion, GeneratedPDF.draft_version_id == DraftVersion.id
    ).where(
        GeneratedPDF.tenant_id == tenant_id,
        GeneratedPDF.encounter_id == encounter_id,
        GeneratedPDF.status == "completed",
        DraftVersion.tenant_id == tenant_id,
        DraftVersion.encounter_id == encounter_id,
        DraftVersion.status.in_(("approved", "finalized")),
    )
    pdf_query = pdf_query.where(GeneratedPDF.draft_version_id == draft_version_id)
    pdf_record = db.scalar(pdf_query.order_by(GeneratedPDF.created_at.desc()).limit(1))
    if pdf_record is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="No completed PDF found for this encounter",
        )

    is_finalized = summary.status == "finalized"
    expected_version_status = "finalized" if is_finalized else "approved"
    current_version_id = db.scalar(
        select(DraftVersion.id)
        .where(
            DraftVersion.tenant_id == tenant_id,
            DraftVersion.encounter_id == encounter_id,
            DraftVersion.status == expected_version_status,
        )
        .order_by(DraftVersion.version_number.desc())
        .limit(1)
    )
    if current_version_id != pdf_record.draft_version_id:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="The requested PDF is not for the current approved draft version",
        )
    verified_version = db.scalar(select(DraftVersion).where(
        DraftVersion.id == pdf_record.draft_version_id,
        DraftVersion.tenant_id == tenant_id,
        DraftVersion.encounter_id == encounter_id,
        DraftVersion.status == ("finalized" if is_finalized else "approved"),
        (DraftVersion.finalized_by_user_id if is_finalized else DraftVersion.approved_by_user_id).is_not(None),
        (DraftVersion.finalized_at if is_finalized else DraftVersion.approved_at).is_not(None),
    ))
    validation = None
    approval_review = None
    finalization = None
    if verified_version is not None:
        validation = db.scalar(select(ValidationResult).where(
            ValidationResult.tenant_id == tenant_id,
            ValidationResult.encounter_id == encounter_id,
            ValidationResult.generation_run_id == verified_version.generation_id,
        ))
        if is_finalized:
            finalization = db.scalar(select(AuditEvent).where(
                AuditEvent.tenant_id == tenant_id,
                AuditEvent.resource_id == encounter_id,
                AuditEvent.action == "encounter.summary.finalized",
                AuditEvent.outcome == "success",
            ).order_by(AuditEvent.created_at.desc()).limit(1))
        else:
            approval_review = db.scalar(select(DoctorReview).where(
                DoctorReview.tenant_id == tenant_id,
                DoctorReview.encounter_id == encounter_id,
                DoctorReview.draft_version_id == pdf_record.draft_version_id,
                DoctorReview.decision == "approved",
                DoctorReview.reviewer_user_id == verified_version.approved_by_user_id,
            ))
    findings = validation_findings(db, validation) if validation is not None else []
    blocking_findings = blocking_validation_findings(findings)
    if is_finalized:
        ack_ok = (not blocking_findings) or (
            finalization is not None and finalization.reason_code == "clinical_findings_acknowledged"
        )
        if (
            validation is None
            or verified_version is None
            or finalization is None
            or not ack_ok
        ):
            raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="Finalization or clinical acknowledgment could not be verified")
    else:
        if (
            verified_version is None
            or validation is None
            or approval_review is None
            or (blocking_findings and not acknowledged_findings(approval_review))
        ):
            raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="Draft approval or clinical acknowledgment could not be verified")

    is_inline = inline is True
    try:
        download_url = (
            get_pdf_download_url(pdf_record.storage_key, tenant_id, disposition="inline")
            if is_inline
            else get_pdf_download_url(pdf_record.storage_key, tenant_id)
        )
    except StorageUnavailable as exc:
        raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail="Private PDF download is temporarily unavailable") from exc

    record_event(
        db,
        action="encounter.pdf.previewed" if is_inline else "encounter.pdf.downloaded",
        resource_type="encounter",
        outcome="success",
        actor_user_id=identity.user.id,
        actor_type="user",
        tenant_id=tenant_id,
        resource_id=encounter_id,
        reason_code="pdf_previewed" if is_inline else "pdf_downloaded",
    )
    db.commit()

    # Increment download count only for downloads, not inline previews
    if not is_inline:
        pdf_record.download_count = (pdf_record.download_count or 0) + 1
        db.commit()

    return PDFDownloadResponse(
        encounter_id=encounter_id,
        draft_version_id=pdf_record.draft_version_id,
        download_url=download_url,
    )


@router.get(
    "/encounters/{encounter_id}/word/download",
    response_model=PDFDownloadResponse,
    tags=["encounters"],
)
def download_word(
    encounter_id: UUID,
    identity: AuthenticatedUser = Depends(get_authenticated_user),
    db: Session = Depends(get_tenant_db),
    draft_version_id: UUID = Query(...),
) -> PDFDownloadResponse:
    """Get a secure download URL for the discharge summary as a Word document.

    Only approved or finalized summaries with a completed PDF can be downloaded
    as Word. The Word document is generated on demand from the same draft data.
    """
    tenant_id = db.info.get("tenant_id") or get_tenant_id_from_db(db, identity.user.id)
    encounter = _get(db, encounter_id, tenant_id)

    summary = encounter.summary
    if summary is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="No discharge summary found for this encounter",
        )
    if summary.status not in ("approved", "finalized"):
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Only approved or finalized summaries have a Word document available",
        )

    # Find the latest approved/finalized draft version (same validation as PDF)
    version_query = select(DraftVersion).where(
        DraftVersion.tenant_id == tenant_id,
        DraftVersion.encounter_id == encounter_id,
        DraftVersion.status.in_(("approved", "finalized")),
    )
    version_query = version_query.where(DraftVersion.id == draft_version_id)
    latest_version = db.scalar(version_query.order_by(DraftVersion.version_number.desc()).limit(1))
    if latest_version is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="No matching draft version found for this encounter",
        )
    expected_version_status = "finalized" if summary.status == "finalized" else "approved"
    current_version_id = db.scalar(
        select(DraftVersion.id)
        .where(
            DraftVersion.tenant_id == tenant_id,
            DraftVersion.encounter_id == encounter_id,
            DraftVersion.status == expected_version_status,
        )
        .order_by(DraftVersion.version_number.desc())
        .limit(1)
    )
    if latest_version.status != expected_version_status or current_version_id != latest_version.id:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="The requested Word document is not for the current approved draft version",
        )

    # Validate draft content completeness
    draft_content = latest_version.content if isinstance(latest_version.content, dict) else {}
    draft_sections = draft_content.get("sections")
    is_finalized = summary.status == "finalized"
    if is_finalized:
        if (
            latest_version.finalized_by_user_id is None
            or latest_version.finalized_at is None
            or draft_content.get("status") != "draft"
            or draft_content.get("requires_clinician_review") is not True
            or not isinstance(draft_sections, dict)
            or not any(isinstance(section, dict) and str(section.get("text", "")).strip() for section in draft_sections.values())
        ):
            raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="Finalized draft content is incomplete")
    else:
        if (
            latest_version.approved_by_user_id is None
            or latest_version.approved_at is None
            or draft_content.get("status") != "draft"
            or draft_content.get("requires_clinician_review") is not True
            or not isinstance(draft_sections, dict)
            or not any(isinstance(section, dict) and str(section.get("text", "")).strip() for section in draft_sections.values())
        ):
            raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="Approved draft content is incomplete")

    # Validate clinical findings
    validation = db.scalar(select(ValidationResult).where(
        ValidationResult.tenant_id == tenant_id,
        ValidationResult.encounter_id == encounter_id,
        ValidationResult.generation_run_id == latest_version.generation_id,
    ))
    findings = validation_findings(db, validation) if validation is not None else []
    blocking_findings = blocking_validation_findings(findings)
    if is_finalized:
        finalization = db.scalar(select(AuditEvent).where(
            AuditEvent.tenant_id == tenant_id,
            AuditEvent.resource_id == encounter_id,
            AuditEvent.action == "encounter.summary.finalized",
            AuditEvent.outcome == "success",
        ).order_by(AuditEvent.created_at.desc()).limit(1))
        ack_ok = (not blocking_findings) or (
            finalization is not None and finalization.reason_code == "clinical_findings_acknowledged"
        )
        if validation is None or finalization is None or not ack_ok:
            raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="Finalization or clinical acknowledgment could not be verified")
    else:
        approval_review = db.scalar(select(DoctorReview).where(
            DoctorReview.tenant_id == tenant_id,
            DoctorReview.encounter_id == encounter_id,
            DoctorReview.draft_version_id == latest_version.id,
            DoctorReview.decision == "approved",
            DoctorReview.reviewer_user_id == latest_version.approved_by_user_id,
        ))
        if (
            validation is None
            or approval_review is None
            or (blocking_findings and not acknowledged_findings(approval_review))
        ):
            raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="Draft approval or clinical acknowledgment could not be verified")

    # Generate Word document from draft data
    try:
        word_bytes = generate_discharge_summary_docx(
            db_session=db,
            encounter=encounter,
            draft_version=latest_version,
        )
    except Exception as exc:
        record_event(
            db,
            action="encounter.word.generated",
            resource_type="encounter",
            outcome="failure",
            actor_user_id=identity.user.id,
            actor_type="user",
            tenant_id=tenant_id,
            resource_id=encounter_id,
            reason_code="generation_failed",
        )
        db.commit()
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Word document generation failed.",
        ) from exc

    # Store in R2
    try:
        storage_key = store_word(
            tenant_id=tenant_id,
            encounter_id=encounter_id,
            word_bytes=word_bytes,
            draft_version_id=latest_version.id,
        )
        download_url = create_word_download_url(storage_key, tenant_id)
    except StorageUnavailable as exc:
        raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail="Word document storage temporarily unavailable") from exc

    record_event(
        db,
        action="encounter.word.downloaded",
        resource_type="encounter",
        outcome="success",
        actor_user_id=identity.user.id,
        actor_type="user",
        tenant_id=tenant_id,
        resource_id=encounter_id,
        reason_code="word_downloaded",
    )
    db.commit()

    return PDFDownloadResponse(
        encounter_id=encounter_id,
        draft_version_id=latest_version.id,
        download_url=download_url,
    )


@router.patch("/encounters/{encounter_id}", response_model=EncounterResponse)
def update_encounter(
    encounter_id: UUID,
    payload: EncounterUpdate,
    identity: AuthenticatedUser = Depends(get_authenticated_user),
    db: Session = Depends(get_tenant_db),
):
    tenant_id = db.info.get("tenant_id") or get_tenant_id_from_db(db, identity.user.id)
    encounter = _get(db, encounter_id, tenant_id)
    patient = db.scalar(
        select(Patient).where(
            Patient.id == encounter.patient_id,
            Patient.tenant_id == tenant_id,
        )
    )
    if patient is None:
        raise HTTPException(status_code=404, detail="Encounter not found")
    summary = encounter.summary
    if summary and summary.status == "approved":
        raise HTTPException(status_code=409, detail="An approved summary cannot be edited")
    fields = payload.model_fields_set
    for field in ("admission_date", "discharge_date", "department", "ward", "bed_number",
                  "attending_doctor_id", "discharge_type", "discharge_condition", "status"):
        if field in fields:
            setattr(encounter, field, getattr(payload, field))
    existing_admission = encounter.admission_date
    existing_discharge = encounter.discharge_date
    if existing_admission and existing_discharge and existing_discharge < existing_admission:
        raise HTTPException(status_code=422, detail="Discharge date cannot be before admission date.")
    if summary:
        if "template_type" in fields: summary.template_type = payload.template_type
        if "clinical_notes" in fields: summary.clinical_notes = payload.clinical_notes
        summary.updated_by_user_id = identity.user.id
    record_event(db, action="encounter.update", resource_type="encounter", outcome="success",
                 actor_user_id=identity.user.id, actor_type="user", tenant_id=encounter.tenant_id, resource_id=encounter.id)
    db.commit()
    db.refresh(encounter)
    if summary: db.refresh(summary)
    return _response(encounter, patient)


@router.delete("/encounters/drafts", status_code=status.HTTP_200_OK)
def delete_all_drafts(
    identity: AuthenticatedUser = Depends(get_authenticated_user),
    db: Session = Depends(get_tenant_db),
):
    """Delete all draft encounters for the current tenant. Returns count of deleted drafts."""
    tenant_id = db.info.get("tenant_id") or get_tenant_id_from_db(db, identity.user.id)
    # Find all draft encounters for this tenant
    eligible_encounter_ids = (
        select(Encounter.id)
        .join(DischargeSummary)
        .where(
            DischargeSummary.status.in_(("draft", "in_review")),
            Encounter.tenant_id == tenant_id,
        )
    )
    draft_encounters = db.scalars(
        select(Encounter)
        .options(joinedload(Encounter.summary))
        .where(Encounter.id.in_(eligible_encounter_ids))
    ).all()
    uploads, generated_pdfs = _delete_encounter_storage(
        db, tenant_id, [encounter.id for encounter in draft_encounters]
    )
    for upload in uploads:
        db.delete(upload)
    for generated_pdf in generated_pdfs:
        db.delete(generated_pdf)

    deleted_count = 0
    for encounter in draft_encounters:
        # Delete summary
        summary = encounter.summary
        if summary:
            db.delete(summary)
        # Delete encounter
        db.delete(encounter)
        deleted_count += 1
    if deleted_count > 0:
        record_event(db, action="encounter.delete_all_drafts", resource_type="encounter", outcome="success",
                     actor_user_id=identity.user.id, actor_type="user", tenant_id=encounter.tenant_id)
    db.commit()
    return {"deleted_count": deleted_count}


def _delete_encounter_storage(
    db: Session,
    tenant_id: UUID,
    encounter_ids: list[UUID],
) -> tuple[list[UploadObject], list[GeneratedPDF]]:
    if not encounter_ids:
        return [], []

    uploads = db.scalars(
        select(UploadObject).where(
            UploadObject.tenant_id == tenant_id,
            UploadObject.encounter_id.in_(encounter_ids),
        )
    ).all()
    versions = db.scalars(
        select(DraftVersion).where(
            DraftVersion.tenant_id == tenant_id,
            DraftVersion.encounter_id.in_(encounter_ids),
        )
    ).all()
    generated_pdfs = db.scalars(
        select(GeneratedPDF).where(
            GeneratedPDF.tenant_id == tenant_id,
            GeneratedPDF.encounter_id.in_(encounter_ids),
        )
    ).all()

    try:
        for upload in uploads:
            if not upload.storage_key.startswith("pending/"):
                delete_upload(upload.storage_key, upload.content_type, tenant_id)
        for generated_pdf in generated_pdfs:
            delete_pdf(generated_pdf.storage_key, tenant_id)
        for version in versions:
            delete_word(
                f"generated-words/{tenant_id}/{version.encounter_id}/versions/{version.id}",
                tenant_id,
            )
    except StorageUnavailable as exc:
        raise HTTPException(
            status_code=503,
            detail="Associated private files could not be deleted; the clinical records were retained.",
        ) from exc
    return uploads, generated_pdfs


@router.delete("/encounters/{encounter_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_encounter(
    encounter_id: UUID,
    identity: AuthenticatedUser = Depends(get_authenticated_user),
    db: Session = Depends(get_tenant_db),
):
    """Delete a draft encounter and its associated summary/uploads. Only drafts can be deleted."""
    tenant_id = db.info.get("tenant_id") or get_tenant_id_from_db(db, identity.user.id)
    encounter = _get(db, encounter_id, tenant_id)
    summary = encounter.summary
    if summary and summary.status not in ("draft", "in_review"):
        raise HTTPException(status_code=409, detail="Only draft summaries can be deleted")
    uploads, generated_pdfs = _delete_encounter_storage(db, tenant_id, [encounter_id])
    for upload in uploads:
        db.delete(upload)
    for generated_pdf in generated_pdfs:
        db.delete(generated_pdf)
    # Delete the summary (cascades via relationship)
    if summary:
        db.delete(summary)
    # Delete the encounter
    db.delete(encounter)
    record_event(db, action="encounter.delete", resource_type="encounter", outcome="success",
                 actor_user_id=identity.user.id, actor_type="user", tenant_id=encounter.tenant_id, resource_id=encounter_id)
    db.commit()

# ---------------------------------------------------------------------------
# Doctor review checkpoint (intermediate review before summary generation)
# ---------------------------------------------------------------------------

class DoctorReviewCheckpointRequest(BaseModel):
    """Request to save the normalized clinical data as a draft at the checkpoint."""

    model_config = {"extra": "forbid"}
    preserve_source_references: bool = True


class DoctorReviewCheckpointResponse(BaseModel):
    """Response for doctor review checkpoint states."""

    model_config = {"extra": "forbid"}
    encounter_id: UUID
    normalized_status: str  # "success", "partial", "empty"
    has_clinical_data: bool
    normalization_available: bool = False
    source_references: list[str] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)
    errors: list[str] = Field(default_factory=list)


def _has_normalized_clinical_data(data: dict | None) -> bool:
    if not isinstance(data, dict):
        return False
    clinical_keys = (
        "diagnoses", "medications", "allergies", "symptoms",
        "examination_findings", "investigations", "procedures",
        "history", "patient_demographics", "medical_record_number",
        "chief_complaint", "clinical_notes",
    )
    return any(bool(data.get(key)) for key in clinical_keys)


def _extract_normalized_source_references(
    normalization_run: NormalizationRun,
    preserve_source_references: bool = True,
) -> list[str]:
    references: list[str] = []
    if normalization_run.source_references:
        references.extend(
            ref for ref in normalization_run.source_references
            if isinstance(ref, str) and ref.strip()
        )

    if preserve_source_references:
        def collect(value):
            if isinstance(value, dict):
                for key, child in value.items():
                    if key == "source_references" and isinstance(child, list):
                        references.extend(
                            ref for ref in child
                            if isinstance(ref, str) and ref.strip()
                        )
                    else:
                        collect(child)
            elif isinstance(value, list):
                for child in value:
                    collect(child)

        collect(normalization_run.normalized_data)

    return list(dict.fromkeys(references))


@router.get(
    "/encounters/{encounter_id}/doctor-review/checkpoint",
    response_model=DoctorReviewCheckpointResponse,
    tags=["encounters"],
)
def get_doctor_review_checkpoint(
    encounter_id: UUID,
    identity: AuthenticatedUser = Depends(get_authenticated_user),
    db: Session = Depends(get_tenant_db),
) -> DoctorReviewCheckpointResponse:
    """Return persisted normalization data for the doctor-review checkpoint."""
    tenant_id = db.info.get("tenant_id") or get_tenant_id_from_db(db, identity.user.id)
    require_tenant_membership(
        db, identity, tenant_id,
        allowed_roles={"doctor", "medical_staff", "hospital_admin"},
    )
    _get(db, encounter_id, tenant_id)

    normalization_run = db.scalar(
        select(NormalizationRun)
        .where(
            NormalizationRun.tenant_id == tenant_id,
            NormalizationRun.encounter_id == encounter_id,
        )
        .order_by(NormalizationRun.created_at.desc(), NormalizationRun.id.desc())
        .limit(1)
    )

    source_references: list[str] = []
    warnings: list[str] = []
    errors: list[str] = []
    has_clinical_data = False
    normalization_available = False
    normalized_status = "empty"

    if normalization_run is not None:
        normalized_status = normalization_run.status or "empty"
        normalization_available = normalization_run.status != "error"
        has_clinical_data = _has_normalized_clinical_data(normalization_run.normalized_data)
        source_references = _extract_normalized_source_references(normalization_run)
        warnings = list(normalization_run.warnings or [])
        errors = list(normalization_run.errors or [])

    if normalization_run is None:
        from app.services.ai.repository import get_latest_extraction
        latest_extraction = get_latest_extraction(db, encounter_id)
        if latest_extraction is not None and latest_extraction.result is not None:
            normalized_status = "partial"
            warnings = ["Clinical normalization has not yet been performed."]

    return DoctorReviewCheckpointResponse(
        encounter_id=encounter_id,
        normalized_status=normalized_status,
        has_clinical_data=has_clinical_data,
        normalization_available=normalization_available,
        source_references=source_references,
        warnings=warnings,
        errors=errors,
    )


class SaveAsDraftRequest(BaseModel):
    """Request to save normalized clinical information as a draft."""

    model_config = {"extra": "forbid"}
    preserve_source_references: bool = True


@router.post(
    "/encounters/{encounter_id}/doctor-review/draft",
    response_model=DoctorReviewCheckpointResponse,
    tags=["encounters"],
)
def save_as_draft(
    encounter_id: UUID,
    payload: SaveAsDraftRequest,
    identity: AuthenticatedUser = Depends(get_authenticated_user),
    db: Session = Depends(get_tenant_db),
) -> DoctorReviewCheckpointResponse:
    """Persist the current generated summary as a resumable draft."""
    tenant_id = db.info.get("tenant_id") or get_tenant_id_from_db(db, identity.user.id)
    require_tenant_membership(
        db, identity, tenant_id,
        allowed_roles={"doctor", "medical_staff", "hospital_admin"},
    )
    encounter = _get(db, encounter_id, tenant_id)
    if encounter.summary is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="No discharge summary found for this encounter.",
        )

    normalization_run = db.scalar(
        select(NormalizationRun)
        .where(
            NormalizationRun.tenant_id == tenant_id,
            NormalizationRun.encounter_id == encounter_id,
        )
        .order_by(NormalizationRun.created_at.desc(), NormalizationRun.id.desc())
        .limit(1)
    )
    if normalization_run is None:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="No clinical normalization record is available to save.",
        )
    if normalization_run.status == "error":
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Cannot save as draft: clinical normalization failed.",
        )

    generation_query = select(GenerationRun).where(
        GenerationRun.tenant_id == tenant_id,
        GenerationRun.encounter_id == encounter_id,
    )
    if normalization_run.execution_id is not None:
        generation_query = generation_query.where(
            GenerationRun.execution_id == normalization_run.execution_id
        )
    else:
        generation_query = generation_query.where(GenerationRun.execution_id.is_(None))
    generation_run = db.scalar(
        generation_query.order_by(GenerationRun.created_at.desc(), GenerationRun.id.desc()).limit(1)
    )
    if generation_run is None or generation_run.status == "error":
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="The generated summary is not available yet. Complete summary generation before saving this draft.",
        )

    summary = encounter.summary
    if summary.status in ("approved", "finalized"):
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="An approved or finalized summary cannot be changed back to a draft.",
        )

    draft_version = db.scalar(
        select(DraftVersion)
        .where(
            DraftVersion.tenant_id == tenant_id,
            DraftVersion.encounter_id == encounter_id,
            DraftVersion.generation_id == generation_run.id,
        )
        .with_for_update()
    )

    source_references = _extract_normalized_source_references(
        normalization_run,
        preserve_source_references=payload.preserve_source_references,
    )
    if draft_version is None:
        generated_sections = generation_run.draft_sections or {}
        if not isinstance(generated_sections, dict) or not any(
            isinstance(section, dict) and str(section.get("text", "")).strip()
            for section in generated_sections.values()
        ):
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="The generated summary has no reviewable content to save as a draft.",
            )
        latest_version_number = db.scalar(
            select(DraftVersion.version_number)
            .where(
                DraftVersion.tenant_id == tenant_id,
                DraftVersion.encounter_id == encounter_id,
            )
            .order_by(DraftVersion.version_number.desc())
            .limit(1)
        ) or 0
        generated_sections = generation_run.draft_sections or {}
        draft_content = {
            "status": "draft",
            "requires_clinician_review": True,
            "sections": generated_sections,
            "global_warnings": list(generation_run.global_warnings or []),
        }
        draft_version = DraftVersion(
            tenant_id=tenant_id,
            encounter_id=encounter_id,
            generation_id=generation_run.id,
            version_number=latest_version_number + 1,
            status="draft",
            content=draft_content,
            source_references=source_references,
        )
        db.add(draft_version)
    else:
        existing_content = draft_version.content if isinstance(draft_version.content, dict) else {}
        existing_sections = existing_content.get("sections", {})
        if not isinstance(existing_sections, dict) or not any(
            isinstance(section, dict) and str(section.get("text", "")).strip()
            for section in existing_sections.values()
        ):
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="The existing draft has no reviewable content. Reload the summary before saving.",
            )
        if draft_version.status in ("approved", "finalized"):
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="An approved or finalized draft version cannot be changed back to a draft.",
            )
        if draft_version.status == "superseded":
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="This draft version has been superseded. Reload the latest summary before saving.",
            )
        draft_version.status = "draft"
        if source_references:
            draft_version.source_references = list(dict.fromkeys(
                list(draft_version.source_references or []) + source_references
            ))

    previous_summary_status = summary.status
    summary.status = "draft"
    summary.updated_by_user_id = identity.user.id

    record_event(
        db,
        action="encounter.ai_summary.draft.save_checkpoint",
        resource_type="encounter",
        outcome="success",
        actor_user_id=identity.user.id,
        actor_type="user",
        tenant_id=tenant_id,
        resource_id=encounter_id,
        reason_code="draft_saved_at_checkpoint",
        previous_status=previous_summary_status,
        new_status="draft",
    )
    db.commit()
    db.refresh(draft_version)
    db.refresh(summary)

    return DoctorReviewCheckpointResponse(
        encounter_id=encounter_id,
        normalized_status=normalization_run.status or "partial",
        has_clinical_data=_has_normalized_clinical_data(normalization_run.normalized_data),
        normalization_available=True,
        source_references=list(draft_version.source_references or []),
        warnings=list(normalization_run.warnings or []),
        errors=list(normalization_run.errors or []),
    )


class ContinueGeneratingRequest(BaseModel):
    """Request to continue summary generation from the doctor review checkpoint."""

    model_config = {"extra": "forbid"}


@router.post(
    "/encounters/{encounter_id}/doctor-review/generate",
    response_model=DoctorReviewCheckpointResponse,
    tags=["encounters"],
)
def continue_generating(
    encounter_id: UUID,
    payload: ContinueGeneratingRequest,
    identity: AuthenticatedUser = Depends(get_authenticated_user),
    db: Session = Depends(get_tenant_db),
) -> DoctorReviewCheckpointResponse:
    """Trigger the summary-generation stage from the doctor review checkpoint.

    Validates that normalized clinical data is available and valid,
    then triggers the actual summary-generation stage.
    """
    tenant_id = db.info.get("tenant_id") or get_tenant_id_from_db(db, identity.user.id)
    membership = require_tenant_membership(db, identity, tenant_id, allowed_roles={"doctor"})
    encounter = _get(db, encounter_id, tenant_id)

    # Find the latest normalization run for this encounter
    normalization_run = db.scalar(
        select(NormalizationRun)
        .where(
            NormalizationRun.tenant_id == tenant_id,
            NormalizationRun.encounter_id == encounter_id,
        )
        .order_by(NormalizationRun.created_at.desc())
        .limit(1)
    )

    if normalization_run is None:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="No normalization result available to continue generation. Ensure clinical normalization has completed.",
        )

    if normalization_run.status == "error":
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Cannot continue generation: clinical normalization failed.",
        )
    # Check if a generation run already exists for this encounter
    existing_generation = db.scalar(
        select(GenerationRun)
        .where(
            GenerationRun.tenant_id == tenant_id,
            GenerationRun.encounter_id == encounter_id,
        )
        .order_by(GenerationRun.created_at.desc())
        .limit(1)
    )

    if existing_generation is not None and existing_generation.status != "error":
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="A summary generation is already in progress for this encounter. "
                    "Wait for it to complete or contact support if this seems incorrect.",
        )

    # Check if a draft already exists from a previous save-as-draft
    existing_draft = db.scalar(
        select(DraftVersion)
        .where(
            DraftVersion.tenant_id == tenant_id,
            DraftVersion.encounter_id == encounter_id,
        )
        .where(DraftVersion.generation_id.isnot(None))
        .order_by(DraftVersion.version_number.desc())
        .limit(1)
    )

    # Update the encounter summary status to indicate generation is starting
    if encounter.summary is not None:
        encounter.summary.status = "in_review"
        encounter.summary.updated_by_user_id = identity.user.id

    # Run the generation pipeline
    from app.services.ai.dependencies import get_pipeline_orchestrator

    orchestrator = get_pipeline_orchestrator()

    try:
        result = orchestrator.process_encounter_with_job(
            db=db,
            tenant_id=tenant_id,
            encounter_id=encounter_id,
        )
    except Exception as e:
        # Reset summary status on failure
        if encounter.summary is not None:
            encounter.summary.status = "draft"
            encounter.summary.updated_by_user_id = identity.user.id
        db.commit()
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Summary generation failed: {str(e)}",
        )

    # Determine the checkpoint response based on the pipeline result
    generation_status = "success"
    if result.status == "error":
        generation_status = "error"
        error_msg = result.errors[0] if result.errors else "Generation failed"
        if "provider error" in error_msg:
            error_msg = "Summary generation provider error - check OpenRouter API credits and model configuration"
        elif "model not found" in error_msg:
            error_msg = "Summary generation model configuration error"

    # Get the generation result if available
    draft_sections: dict[str, dict] = {}
    global_warnings: list[str] = []
    if result.generation_result and result.generation_result.draft:
        draft_sections = result.generation_result.draft.sections or {}
        global_warnings = result.generation_result.draft.global_warnings or []

    return DoctorReviewCheckpointResponse(
        encounter_id=encounter_id,
        normalized_status=normalization_run.status or "partial",
        has_clinical_data=_has_normalized_clinical_data(normalization_run.normalized_data),
        normalization_available=True,
        source_references=_extract_normalized_source_references(normalization_run),
        warnings=global_warnings,
        errors=[result.errors[0]] if result.errors else [] if result.status == "error" else [],
    )
