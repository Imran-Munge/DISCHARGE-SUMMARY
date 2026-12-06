from datetime import datetime, timezone
from io import BytesIO
from zipfile import ZIP_DEFLATED, ZipFile
from uuid import UUID, uuid4

from fastapi import APIRouter, Depends, HTTPException, Query, Request, status
from starlette.responses import Response
from sqlalchemy import and_, func, or_, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.authz import (
    AuthenticatedUser,
    get_authenticated_user,
    get_tenant_db,
    get_tenant_id_from_db,
    require_tenant_membership,
    require_trusted_origin,
)
from app.models import (
    AuditEvent,
    DischargeSummary,
    DoctorReview,
    DraftVersion,
    Encounter,
    GeneratedPDF,
    Patient,
    PatientBatch,
    PatientBatchItem,
    ProcessingJob,
    Tenant,
    UploadObject,
)
from app.schemas.batches import (
    BatchEncounterSummary,
    BatchPatientSummary,
    PatientBatchCreateRequest,
    PatientBatchItemResponse,
    PatientBatchResponse,
)
from app.services.audit import record_event
from app.services.ai.repository import retry_processing_job
from app.core.config import settings
from app.services.storage import StorageUnavailable
from app.services.storage_factory import get_pdf_storage


router = APIRouter(prefix="/v1/batches", tags=["patient-batches"])
MAX_PATIENTS_PER_BATCH = 5
MAX_ACTIVE_BATCHES_PER_TENANT = 3
ACTIVE_BATCH_STATUSES = ("created", "queued", "processing", "partially_failed")
ACTIVE_ENCOUNTER_STATUSES = ("draft", "in_progress")


def _new_encounter_number(db: Session, tenant_id: UUID) -> str:
    year = datetime.now(timezone.utc).year
    while True:
        candidate = f"ENC-{year}-{uuid4().hex[:8].upper()}"
        exists = db.scalar(
            select(Encounter.id).where(
                Encounter.tenant_id == tenant_id,
                Encounter.encounter_number == candidate,
            )
        )
        if exists is None:
            return candidate


def _finalized_pdf_map(
    db: Session,
    encounter_ids: list[UUID],
    tenant_id: UUID,
) -> dict[UUID, tuple[DraftVersion, GeneratedPDF]]:
    """Return eligible PDFs for individually finalized or doctor-approved drafts."""
    if not encounter_ids:
        return {}
    rows = db.execute(
        select(DraftVersion, GeneratedPDF)
        .join(
            DischargeSummary,
            (DischargeSummary.tenant_id == DraftVersion.tenant_id)
            & (DischargeSummary.encounter_id == DraftVersion.encounter_id)
            & (DischargeSummary.status.in_(("finalized", "approved"))),
        )
        .join(
            GeneratedPDF,
            (GeneratedPDF.tenant_id == DraftVersion.tenant_id)
            & (GeneratedPDF.encounter_id == DraftVersion.encounter_id)
            & (GeneratedPDF.draft_version_id == DraftVersion.id)
            & (GeneratedPDF.status == "completed"),
        )
        .join(
            AuditEvent,
            (AuditEvent.tenant_id == DraftVersion.tenant_id)
            & (AuditEvent.resource_id == DraftVersion.encounter_id)
            & (AuditEvent.action.in_(("encounter.summary.finalized", "encounter.doctor_review.approved")))
            & (AuditEvent.outcome == "success"),
        )
        .where(
            DraftVersion.tenant_id == tenant_id,
            DraftVersion.encounter_id.in_(encounter_ids),
            DraftVersion.status.in_(("finalized", "approved")),
        )
        .order_by(
            DraftVersion.encounter_id,
            DraftVersion.version_number.desc(),
            GeneratedPDF.created_at.desc(),
        )
    ).all()

    eligible: dict[UUID, tuple[DraftVersion, GeneratedPDF]] = {}
    for version, pdf in rows:
        if version.encounter_id in eligible:
            continue
        if version.status == "finalized":
            if version.finalized_by_user_id is None or version.finalized_at is None:
                continue
            valid_audit = db.scalar(select(AuditEvent.id).where(
                AuditEvent.tenant_id == tenant_id,
                AuditEvent.resource_id == version.encounter_id,
                AuditEvent.action == "encounter.summary.finalized",
                AuditEvent.outcome == "success",
            ))
        else:
            if version.approved_by_user_id is None or version.approved_at is None:
                continue
            approved_review = db.scalar(select(DoctorReview.id).where(
                DoctorReview.tenant_id == tenant_id,
                DoctorReview.encounter_id == version.encounter_id,
                DoctorReview.draft_version_id == version.id,
                DoctorReview.reviewer_user_id == version.approved_by_user_id,
                DoctorReview.decision == "approved",
            ))
            valid_audit = db.scalar(select(AuditEvent.id).where(
                AuditEvent.tenant_id == tenant_id,
                AuditEvent.resource_id == version.encounter_id,
                AuditEvent.actor_user_id == version.approved_by_user_id,
                AuditEvent.action == "encounter.doctor_review.approved",
                AuditEvent.outcome == "success",
            )) if approved_review is not None else None
        if valid_audit is None:
            continue
        content = version.content if isinstance(version.content, dict) else {}
        sections = content.get("sections")
        if (
            content.get("status") != "draft"
            or content.get("requires_clinician_review") is not True
            or not isinstance(sections, dict)
            or not any(
                isinstance(section, dict) and str(section.get("text", "")).strip()
                for section in sections.values()
            )
        ):
            continue
        eligible[version.encounter_id] = (version, pdf)
    return eligible


def _batch_response(
    db: Session,
    batch: PatientBatch,
    tenant_id: UUID,
) -> PatientBatchResponse:
    rows = db.execute(
        select(PatientBatchItem, Patient, Encounter)
        .join(
            Patient,
            (Patient.id == PatientBatchItem.patient_id)
            & (Patient.tenant_id == PatientBatchItem.tenant_id),
        )
        .join(
            Encounter,
            (Encounter.id == PatientBatchItem.encounter_id)
            & (Encounter.tenant_id == PatientBatchItem.tenant_id)
            & (Encounter.patient_id == PatientBatchItem.patient_id),
        )
        .where(
            PatientBatchItem.batch_id == batch.id,
            PatientBatchItem.tenant_id == tenant_id,
        )
        .order_by(PatientBatchItem.created_at, PatientBatchItem.id)
    ).all()

    encounter_ids = [encounter.id for _item, _patient, encounter in rows]
    finalized_pdfs = _finalized_pdf_map(db, encounter_ids, tenant_id)
    summary_statuses: dict[UUID, str] = {}
    latest_pdfs: dict[UUID, GeneratedPDF] = {}
    if encounter_ids:
        for enc_id, sum_status in db.execute(
            select(DischargeSummary.encounter_id, DischargeSummary.status).where(
                DischargeSummary.tenant_id == tenant_id,
                DischargeSummary.encounter_id.in_(encounter_ids),
            )
        ).all():
            summary_statuses[enc_id] = sum_status
        for pdf_row in db.scalars(
            select(GeneratedPDF)
            .where(
                GeneratedPDF.tenant_id == tenant_id,
                GeneratedPDF.encounter_id.in_(encounter_ids),
            )
            .order_by(GeneratedPDF.created_at.desc())
        ).all():
            if pdf_row.encounter_id not in latest_pdfs:
                latest_pdfs[pdf_row.encounter_id] = pdf_row

    items = []
    for item, patient, encounter in rows:
        finalized_entry = finalized_pdfs.get(encounter.id)
        finalized_version = finalized_entry[0] if finalized_entry else None
        latest_pdf = latest_pdfs.get(encounter.id)
        if finalized_version is not None:
            pdf_status = "completed"
            pdf_failure_reason = None
            pdf_draft_version_id = finalized_version.id
        elif latest_pdf is not None and latest_pdf.status in ("pending", "failed"):
            pdf_status = latest_pdf.status
            pdf_failure_reason = latest_pdf.failure_reason if latest_pdf.status == "failed" else None
            pdf_draft_version_id = latest_pdf.draft_version_id
        else:
            pdf_status = "none"
            pdf_failure_reason = None
            pdf_draft_version_id = None
        items.append(PatientBatchItemResponse(
            id=item.id,
            patient=BatchPatientSummary(
                id=patient.id,
                patient_code=patient.patient_code,
                name=patient.name,
            ),
            encounter=BatchEncounterSummary(
                id=encounter.id,
                tenant_id=encounter.tenant_id,
                encounter_number=encounter.encounter_number,
                status=encounter.status,
            ),
            encounter_created=item.encounter_created,
            status=item.status,
            processing_job_id=item.processing_job_id,
            attempt_count=item.attempt_count,
            max_attempts=item.max_attempts,
            next_attempt_at=item.next_attempt_at,
            last_error_code=item.last_error_code,
            finished_at=item.finished_at,
            finalized_pdf_available=finalized_version is not None,
            finalized_draft_version_id=finalized_version.id if finalized_version else None,
            summary_status=summary_statuses.get(encounter.id),
            pdf_status=pdf_status,
            pdf_failure_reason=pdf_failure_reason,
            pdf_draft_version_id=pdf_draft_version_id,
            created_at=item.created_at,
        ))
    return PatientBatchResponse(
        id=batch.id,
        status=batch.status,
        patient_count=len(items),
        queued_count=sum(item.status == "queued" for item in items),
        processing_count=sum(item.status == "processing" for item in items),
        completed_count=sum(item.status == "completed" for item in items),
        failed_count=sum(item.status == "failed" for item in items),
        created_by_user_id=batch.created_by_user_id,
        created_at=batch.created_at,
        updated_at=batch.updated_at,
        items=items,
    )


@router.post(
    "",
    response_model=PatientBatchResponse,
    status_code=status.HTTP_201_CREATED,
)
def create_patient_batch(
    payload: PatientBatchCreateRequest,
    request: Request,
    _origin: None = Depends(require_trusted_origin),
    identity: AuthenticatedUser = Depends(get_authenticated_user),
    db: Session = Depends(get_tenant_db),
) -> PatientBatchResponse:
    """Create a batch for one to five existing patients.

    Every batch item receives a new encounter and standard draft summary.
    Existing encounters and summaries are never reused or modified.
    """
    if len(payload.patients) > MAX_PATIENTS_PER_BATCH:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=f"A batch can contain at most {MAX_PATIENTS_PER_BATCH} patients.",
        )

    tenant_id = db.info.get("tenant_id") or get_tenant_id_from_db(db, identity.user.id)
    require_tenant_membership(
        db,
        identity,
        tenant_id,
        allowed_roles={"doctor", "medical_staff", "hospital_admin"},
    )

    # Serialize batch creation per tenant so concurrent requests cannot exceed
    # the active-batch limit.
    tenant = db.scalar(select(Tenant).where(Tenant.id == tenant_id).with_for_update())
    if tenant is None:
        raise HTTPException(status_code=404, detail="Hospital workspace not found.")
    active_batch_count = db.scalar(
        select(func.count(PatientBatch.id)).where(
            PatientBatch.tenant_id == tenant_id,
            PatientBatch.status.in_(ACTIVE_BATCH_STATUSES),
        )
    ) or 0
    if active_batch_count >= MAX_ACTIVE_BATCHES_PER_TENANT:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"A hospital can have at most {MAX_ACTIVE_BATCHES_PER_TENANT} active batches. Complete or delete an existing batch before creating another.",
        )

    # Validate the entire patient selection before creating any rows. This
    # prevents a partially-created batch if any patient is invalid.
    plans: list[dict] = []
    for selection in payload.patients:
        patient = db.scalar(
            select(Patient)
            .where(
                Patient.id == selection.patient_id,
                Patient.tenant_id == tenant_id,
                Patient.archived_at.is_(None),
            )
            .with_for_update()
        )
        if patient is None:
            raise HTTPException(status_code=404, detail="Patient not found")

        # A patient can have multiple independent admissions/summary workflows.
        # Never reuse an existing encounter for a new batch.
        active_batch_item = db.scalar(
            select(PatientBatchItem.id)
            .join(PatientBatch, PatientBatch.id == PatientBatchItem.batch_id)
            .where(
                PatientBatchItem.tenant_id == tenant_id,
                PatientBatchItem.patient_id == patient.id,
                or_(
                    PatientBatchItem.status.in_(("selected", "queued", "processing")),
                    and_(
                        PatientBatchItem.status == "failed",
                        PatientBatchItem.processing_job_id.is_not(None),
                        PatientBatchItem.attempt_count < PatientBatchItem.max_attempts,
                    ),
                ),
            )
            .limit(1)
        )
        if active_batch_item is not None:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="This patient is already included in an active batch.",
            )

        plans.append(
            {
                "patient": patient,
                "encounter": None,
                "encounter_created": True,
                "create_summary": True,
            }
        )

    batch = PatientBatch(
        tenant_id=tenant_id,
        created_by_user_id=identity.user.id,
        status="created",
    )
    db.add(batch)
    db.flush()

    for plan in plans:
        patient = plan["patient"]
        encounter = plan["encounter"]
        if encounter is None:
            encounter = Encounter(
                tenant_id=tenant_id,
                patient_id=patient.id,
                encounter_number=_new_encounter_number(db, tenant_id),
                status="draft",
                created_by_user_id=identity.user.id,
            )
            db.add(encounter)
            db.flush()

        if plan["create_summary"]:
            summary = DischargeSummary(
                tenant_id=tenant_id,
                patient_id=patient.id,
                encounter_id=encounter.id,
                template_type="standard",
                status="draft",
                created_by_user_id=identity.user.id,
                updated_by_user_id=identity.user.id,
            )
            encounter.summary = summary
            db.add(summary)

        db.add(
            PatientBatchItem(
                tenant_id=tenant_id,
                batch_id=batch.id,
                patient_id=patient.id,
                encounter_id=encounter.id,
                encounter_created=plan["encounter_created"],
                status="selected",
            )
        )

    record_event(
        db,
        action="patient_batch.create",
        resource_type="patient_batch",
        outcome="success",
        actor_user_id=identity.user.id,
        actor_type="user",
        tenant_id=tenant_id,
        resource_id=batch.id,
        reason_code="patient_batch_created",
        new_status="created",
        request_id=request.headers.get("x-request-id"),
    )
    db.flush()
    response = _batch_response(db, batch, tenant_id)
    db.commit()
    return response


@router.post(
    "/{batch_id}/process",
    response_model=PatientBatchResponse,
    status_code=status.HTTP_202_ACCEPTED,
)
def start_patient_batch_processing(
    batch_id: UUID,
    request: Request,
    _origin: None = Depends(require_trusted_origin),
    identity: AuthenticatedUser = Depends(get_authenticated_user),
    db: Session = Depends(get_tenant_db),
) -> PatientBatchResponse:
    """Validate every patient first, then enqueue one independent job per patient."""
    tenant_id = db.info.get("tenant_id") or get_tenant_id_from_db(db, identity.user.id)
    require_tenant_membership(
        db,
        identity,
        tenant_id,
        allowed_roles={"doctor", "medical_staff", "hospital_admin"},
    )
    batch = db.scalar(
        select(PatientBatch)
        .where(PatientBatch.id == batch_id, PatientBatch.tenant_id == tenant_id)
        .with_for_update()
    )
    if batch is None:
        raise HTTPException(status_code=404, detail="Batch not found")
    if batch.status != "created":
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="This batch has already been submitted for processing.",
        )

    items = db.scalars(
        select(PatientBatchItem)
        .where(
            PatientBatchItem.batch_id == batch.id,
            PatientBatchItem.tenant_id == tenant_id,
        )
        .order_by(PatientBatchItem.created_at, PatientBatchItem.id)
        .with_for_update()
    ).all()
    if not items:
        raise HTTPException(status_code=409, detail="This batch has no patients.")

    # No ProcessingJob rows are inserted until every patient and every upload
    # has passed validation. This keeps a failed batch submission all-or-nothing.
    validated_items: list[PatientBatchItem] = []
    for item in items:
        encounter = db.scalar(
            select(Encounter).where(
                Encounter.id == item.encounter_id,
                Encounter.tenant_id == tenant_id,
                Encounter.patient_id == item.patient_id,
            )
        )
        if encounter is None:
            raise HTTPException(status_code=404, detail="Encounter not found for a batch patient.")
        if encounter.status not in ACTIVE_ENCOUNTER_STATUSES:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="A batch patient no longer has an active encounter.",
            )

        summary = encounter.summary
        if summary is None or summary.status != "draft":
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="Every batch patient must have a draft summary that is not under review or finalized.",
            )

        uploads = db.scalars(
            select(UploadObject)
            .where(
                UploadObject.tenant_id == tenant_id,
                UploadObject.encounter_id == encounter.id,
            )
            .order_by(UploadObject.created_at, UploadObject.id)
            .with_for_update()
        ).all()

        eligible_statuses = {"ready", "clean", "policy_exempt"}
        pending_statuses = {"pending_upload"}
        if not settings.MALWARE_SCANNING_ENABLED:
            eligible_statuses.add("quarantined")
        else:
            pending_statuses.add("quarantined")

        eligible_uploads = [
            upload for upload in uploads if upload.status in eligible_statuses
        ]
        if not eligible_uploads:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="Every patient needs at least one document that has completed the configured security validation policy.",
            )

        # Rejected uploads are excluded from the processing context and do not
        # block a later clean replacement. In-flight or unknown states fail
        # closed so no upload can be processed before validation is complete.
        unknown_statuses = {
            upload.status
            for upload in uploads
            if upload.status not in eligible_statuses | pending_statuses | {"rejected"}
        }
        if any(upload.status in pending_statuses for upload in uploads) or unknown_statuses:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="All non-rejected uploads must finish security validation before batch processing can start.",
            )

        active_job = db.scalar(
            select(ProcessingJob.id)
            .where(
                ProcessingJob.tenant_id == tenant_id,
                ProcessingJob.encounter_id == encounter.id,
                ProcessingJob.job_type == "discharge_summary_generation",
                ProcessingJob.status.in_(("queued", "running")),
            )
            .limit(1)
        )
        if active_job is not None:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="One of the selected encounters already has a processing job in progress.",
            )
        validated_items.append(item)

    now = datetime.now(timezone.utc)
    for item in validated_items:
        job = ProcessingJob(
            tenant_id=tenant_id,
            encounter_id=item.encounter_id,
            job_type="discharge_summary_generation",
            status="queued",
            retry_count=0,
            max_retries=settings.BATCH_PROCESSING_MAX_ATTEMPTS,
        )
        try:
            # Savepoint catches a concurrent single-patient job insert without
            # poisoning the batch transaction or persisting partial queue rows.
            with db.begin_nested():
                db.add(job)
                db.flush()
        except IntegrityError as exc:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="One of the selected encounters already has a processing job in progress.",
            ) from exc

        item.processing_job_id = job.id
        item.status = "queued"
        item.attempt_count = 0
        item.max_attempts = settings.BATCH_PROCESSING_MAX_ATTEMPTS
        item.next_attempt_at = now
        item.locked_at = None
        item.lease_token = None
        item.last_error_code = None
        item.finished_at = None

    batch.status = "queued"
    record_event(
        db,
        action="patient_batch.processing.queued",
        resource_type="patient_batch",
        outcome="success",
        actor_user_id=identity.user.id,
        actor_type="user",
        tenant_id=tenant_id,
        resource_id=batch.id,
        reason_code="batch_processing_queued",
        previous_status="created",
        new_status="queued",
        request_id=request.headers.get("x-request-id"),
    )
    db.flush()
    response = _batch_response(db, batch, tenant_id)
    db.commit()
    return response


@router.post(
    "/{batch_id}/items/{item_id}/retry",
    response_model=PatientBatchResponse,
    status_code=status.HTTP_202_ACCEPTED,
)
def retry_patient_batch_item(
    batch_id: UUID,
    item_id: UUID,
    request: Request,
    _origin: None = Depends(require_trusted_origin),
    identity: AuthenticatedUser = Depends(get_authenticated_user),
    db: Session = Depends(get_tenant_db),
) -> PatientBatchResponse:
    """Manually retry one failed patient without restarting other batch items."""
    tenant_id = db.info.get("tenant_id") or get_tenant_id_from_db(db, identity.user.id)
    require_tenant_membership(
        db,
        identity,
        tenant_id,
        allowed_roles={"doctor", "medical_staff", "hospital_admin"},
    )
    # Match the worker's item-then-batch lock order. Retry only locks the
    # requested item first, then serializes the aggregate batch status update.
    item = db.scalar(
        select(PatientBatchItem)
        .where(
            PatientBatchItem.id == item_id,
            PatientBatchItem.batch_id == batch_id,
            PatientBatchItem.tenant_id == tenant_id,
        )
        .with_for_update()
    )
    if item is None:
        raise HTTPException(status_code=404, detail="Batch patient not found")
    batch = db.scalar(
        select(PatientBatch)
        .where(PatientBatch.id == batch_id, PatientBatch.tenant_id == tenant_id)
        .with_for_update()
    )
    if batch is None:
        raise HTTPException(status_code=404, detail="Batch not found")
    if item.status != "failed" or item.processing_job_id is None:
        raise HTTPException(
            status_code=409,
            detail="Only a failed batch patient can be retried.",
        )
    if item.attempt_count >= item.max_attempts:
        raise HTTPException(
            status_code=409,
            detail="This patient has reached the automatic attempt limit. Contact support before retrying.",
        )
    job = db.scalar(
        select(ProcessingJob).where(
            ProcessingJob.id == item.processing_job_id,
            ProcessingJob.tenant_id == tenant_id,
            ProcessingJob.encounter_id == item.encounter_id,
        ).with_for_update()
    )
    if job is None or job.status != "failed":
        raise HTTPException(status_code=409, detail="The failed processing job is not available for retry.")
    retried = retry_processing_job(db=db, job_id=job.id)
    if retried is None:
        raise HTTPException(
            status_code=409,
            detail="The processing job cannot be retried automatically.",
        )

    now = datetime.now(timezone.utc)
    item.status = "queued"
    item.next_attempt_at = now
    item.locked_at = None
    item.lease_token = None
    item.finished_at = None
    item.last_error_code = None
    from app.services.batch_processing_jobs import refresh_batch_status
    refresh_batch_status(db, batch_id=batch.id, tenant_id=tenant_id)
    record_event(
        db,
        action="patient_batch.item.manual_retry",
        resource_type="patient_batch_item",
        outcome="success",
        actor_user_id=identity.user.id,
        actor_type="user",
        tenant_id=tenant_id,
        resource_id=item.id,
        reason_code="manual_retry",
        previous_status="failed",
        new_status="queued",
        request_id=request.headers.get("x-request-id"),
    )
    db.flush()
    response = _batch_response(db, batch, tenant_id)
    db.commit()
    return response


@router.delete("/{batch_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_patient_batch(
    batch_id: UUID,
    request: Request,
    _origin: None = Depends(require_trusted_origin),
    identity: AuthenticatedUser = Depends(get_authenticated_user),
    db: Session = Depends(get_tenant_db),
) -> Response:
    """Delete a batch record without deleting patient encounters or documents.

    Queued jobs are cancelled first. A batch cannot be deleted while any
    patient's processing job is actively running.
    """
    tenant_id = db.info.get("tenant_id") or get_tenant_id_from_db(db, identity.user.id)
    require_tenant_membership(
        db,
        identity,
        tenant_id,
        allowed_roles={"doctor", "medical_staff", "hospital_admin"},
    )
    # Follow the worker's item -> job -> batch lock order. Reversing this
    # order could deadlock a worker that is finishing a patient at the same time.
    items = db.scalars(
        select(PatientBatchItem)
        .where(
            PatientBatchItem.batch_id == batch_id,
            PatientBatchItem.tenant_id == tenant_id,
        )
        .with_for_update()
    ).all()
    job_ids = [item.processing_job_id for item in items if item.processing_job_id]
    jobs = db.scalars(
        select(ProcessingJob)
        .where(ProcessingJob.id.in_(job_ids), ProcessingJob.tenant_id == tenant_id)
        .with_for_update()
    ).all() if job_ids else []
    batch = db.scalar(
        select(PatientBatch)
        .where(PatientBatch.id == batch_id, PatientBatch.tenant_id == tenant_id)
        .with_for_update()
    )
    if batch is None:
        raise HTTPException(status_code=404, detail="Batch not found")

    running_job_ids = {job.id for job in jobs if job.status == "running"}
    if running_job_ids or any(item.status == "processing" for item in items):
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="This batch cannot be deleted while patient processing is running. Wait until processing finishes, then delete it.",
        )

    for job in jobs:
        if job.status == "queued":
            job.status = "cancelled"
            job.completed_at = datetime.now(timezone.utc)
            job.failure_details = "Cancelled because the parent batch was deleted."

    record_event(
        db,
        action="patient_batch.delete",
        resource_type="patient_batch",
        outcome="success",
        actor_user_id=identity.user.id,
        actor_type="user",
        tenant_id=tenant_id,
        resource_id=batch.id,
        reason_code="patient_batch_deleted",
        previous_status=batch.status,
        request_id=request.headers.get("x-request-id"),
    )
    db.delete(batch)
    db.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.get("", response_model=list[PatientBatchResponse])
def list_patient_batches(
    limit: int = Query(default=20, ge=1, le=100),
    identity: AuthenticatedUser = Depends(get_authenticated_user),
    db: Session = Depends(get_tenant_db),
) -> list[PatientBatchResponse]:
    tenant_id = db.info.get("tenant_id") or get_tenant_id_from_db(db, identity.user.id)
    require_tenant_membership(
        db,
        identity,
        tenant_id,
        allowed_roles={"doctor", "medical_staff", "hospital_admin"},
    )
    batches = db.scalars(
        select(PatientBatch)
        .where(PatientBatch.tenant_id == tenant_id)
        .order_by(PatientBatch.created_at.desc(), PatientBatch.id.desc())
        .limit(limit)
    ).all()
    return [_batch_response(db, batch, tenant_id) for batch in batches]


@router.get("/{batch_id}/pdfs.zip", tags=["patient-batches"])
def download_finalized_batch_pdfs(
    batch_id: UUID,
    identity: AuthenticatedUser = Depends(get_authenticated_user),
    db: Session = Depends(get_tenant_db),
) -> Response:
    """Download only completed PDFs for individually finalized patient summaries."""
    tenant_id = db.info.get("tenant_id") or get_tenant_id_from_db(db, identity.user.id)
    require_tenant_membership(
        db,
        identity,
        tenant_id,
        allowed_roles={"doctor", "medical_staff", "hospital_admin"},
    )
    batch = db.scalar(
        select(PatientBatch).where(
            PatientBatch.id == batch_id,
            PatientBatch.tenant_id == tenant_id,
        )
    )
    if batch is None:
        raise HTTPException(status_code=404, detail="Batch not found")

    rows = db.execute(
        select(PatientBatchItem, Patient, Encounter)
        .join(Patient, (Patient.id == PatientBatchItem.patient_id) & (Patient.tenant_id == tenant_id))
        .join(Encounter, (Encounter.id == PatientBatchItem.encounter_id) & (Encounter.tenant_id == tenant_id))
        .where(PatientBatchItem.batch_id == batch.id, PatientBatchItem.tenant_id == tenant_id)
        .order_by(PatientBatchItem.created_at, PatientBatchItem.id)
    ).all()

    finalized_pdfs = _finalized_pdf_map(
        db, [encounter.id for _item, _patient, encounter in rows], tenant_id
    )
    archive = BytesIO()
    included = 0
    try:
        storage = None
        with ZipFile(archive, "w", compression=ZIP_DEFLATED) as zipped:
            for _item, patient, encounter in rows:
                finalized_entry = finalized_pdfs.get(encounter.id)
                if finalized_entry is None:
                    continue
                _version, pdf = finalized_entry
                if storage is None:
                    storage = get_pdf_storage()
                pdf_bytes = storage.read_pdf(pdf.storage_key, tenant_id)
                safe_patient_code = patient.patient_code.replace("/", "_").replace("\\", "_")
                safe_encounter_number = encounter.encounter_number.replace("/", "_").replace("\\", "_")
                zipped.writestr(
                    f"{safe_patient_code}_{safe_encounter_number}.pdf",
                    pdf_bytes,
                )
                included += 1
    except StorageUnavailable as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Private PDF storage is temporarily unavailable.",
        ) from exc

    if included == 0:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="No finalized PDFs are ready for this batch. Each patient must be independently approved, finalized, and have a completed PDF.",
        )

    record_event(
        db,
        action="patient_batch.finalized_pdfs.download",
        resource_type="patient_batch",
        outcome="success",
        actor_user_id=identity.user.id,
        actor_type="user",
        tenant_id=tenant_id,
        resource_id=batch.id,
        reason_code="finalized_batch_pdfs_downloaded",
        request_id=None,
    )
    db.commit()
    archive.seek(0)
    return Response(
        content=archive.getvalue(),
        media_type="application/zip",
        headers={
            "Content-Disposition": f'attachment; filename="batch-{str(batch.id)[:8]}-finalized-pdfs.zip"',
            "Cache-Control": "no-store",
        },
    )


@router.get("/{batch_id}", response_model=PatientBatchResponse)
def get_patient_batch(
    batch_id: UUID,
    identity: AuthenticatedUser = Depends(get_authenticated_user),
    db: Session = Depends(get_tenant_db),
) -> PatientBatchResponse:
    tenant_id = db.info.get("tenant_id") or get_tenant_id_from_db(db, identity.user.id)
    require_tenant_membership(
        db,
        identity,
        tenant_id,
        allowed_roles={"doctor", "medical_staff", "hospital_admin"},
    )
    batch = db.scalar(
        select(PatientBatch).where(
            PatientBatch.id == batch_id,
            PatientBatch.tenant_id == tenant_id,
        )
    )
    if batch is None:
        raise HTTPException(status_code=404, detail="Batch not found")
    return _batch_response(db, batch, tenant_id)
