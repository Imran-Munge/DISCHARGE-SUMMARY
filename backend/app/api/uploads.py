from uuid import UUID, uuid4

from fastapi import APIRouter, Depends, File, Header, HTTPException, Query, Request, Response, UploadFile, status
from fastapi.responses import Response as RawResponse
from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app.core.authz import AuthenticatedUser, get_authenticated_user, get_tenant_db_for_path, require_tenant_membership, require_trusted_origin
from app.core.config import settings
from app.core.performance import measure_operation
from app.models import Encounter, PatientBatch, PatientBatchItem, UploadObject, UploadScanJob
from app.schemas.auth import EncounterUploadResponse, UploadCreateRequest, UploadCreateResponse, UploadResponse
from app.services.audit import record_event
from app.services.storage_factory import (
    store_upload, read_upload, validate_upload,
    delete_upload as delete_upload_from_storage,
    finalize_upload, get_upload_storage, StorageUnavailable, InvalidUpload,
)
from app.services.upload_scan_jobs import enqueue_upload_scan
from datetime import datetime, timezone

router = APIRouter(prefix="/v1/tenants/{tenant_id}/uploads", tags=["uploads"])


@router.post("", response_model=UploadCreateResponse, status_code=status.HTTP_201_CREATED)
@measure_operation("upload.initiation")
def create_upload(
    tenant_id: UUID,
    payload: UploadCreateRequest,
    request: Request,
    response: Response,
    _origin: None = Depends(require_trusted_origin),
    identity: AuthenticatedUser = Depends(get_authenticated_user),
    db: Session = Depends(get_tenant_db_for_path),
) -> UploadCreateResponse:
    encounter = db.scalar(
        select(Encounter)
        .where(
            Encounter.id == payload.encounter_id,
            Encounter.tenant_id == tenant_id,
        )
        .with_for_update()
    )
    if encounter is None:
        raise HTTPException(status_code=404, detail="Encounter not found")

    # Lock the active batch row before reserving an upload. The batch-start
    # endpoint locks the same row, so a single-patient upload cannot race with
    # submission and appear after the batch's upload validation has completed.
    active_batch = db.scalar(
        select(PatientBatch)
        .join(
            PatientBatchItem,
            (PatientBatchItem.batch_id == PatientBatch.id)
            & (PatientBatchItem.tenant_id == PatientBatch.tenant_id),
        )
        .where(
            PatientBatch.tenant_id == tenant_id,
            PatientBatchItem.tenant_id == tenant_id,
            PatientBatchItem.encounter_id == encounter.id,
            PatientBatch.status.in_(("created", "queued", "processing")),
        )
        .with_for_update(of=PatientBatch)
    )

    if payload.batch_id is None and active_batch is not None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="This encounter is reserved by an active patient batch. Upload documents through that batch's patient section.",
        )

    if payload.batch_id is not None and payload.batch_item_id is not None:
        require_tenant_membership(
            db,
            identity,
            tenant_id,
            allowed_roles={"doctor", "medical_staff", "hospital_admin"},
        )
        if active_batch is None or active_batch.id != payload.batch_id or active_batch.status != "created":
            raise HTTPException(
                status_code=404,
                detail="Batch item not found for this encounter.",
            )
        batch_item = db.scalar(
            select(PatientBatchItem).where(
                PatientBatchItem.id == payload.batch_item_id,
                PatientBatchItem.batch_id == payload.batch_id,
                PatientBatchItem.tenant_id == tenant_id,
                PatientBatchItem.encounter_id == encounter.id,
            )
        )
        if batch_item is None:
            # Do not reveal whether a batch, item, or encounter exists in
            # another tenant or in a different batch.
            raise HTTPException(
                status_code=404,
                detail="Batch item not found for this encounter.",
            )

    if payload.size_bytes > settings.UPLOAD_MAX_BYTES:
        raise HTTPException(status_code=413, detail="Upload exceeds the configured size limit")
    original_filename = payload.original_filename.replace("\\", "/").split("/")[-1]
    original_filename = "".join(character for character in original_filename if character.isprintable()).strip()
    if not original_filename:
        raise HTTPException(status_code=422, detail="A valid filename is required")

    # Validate storage is configured
    try:
        get_upload_storage()
    except StorageUnavailable as exc:
        raise HTTPException(status_code=503, detail="Private upload storage is unavailable") from exc

    upload_id = uuid4()

    upload = UploadObject(
        id=upload_id,
        tenant_id=tenant_id,
        encounter_id=encounter.id,
        uploaded_by_user_id=identity.user.id,
        original_filename=original_filename[:255],
        storage_key=f"pending/{tenant_id}/{upload_id}",
        content_type=payload.content_type,
        expected_bytes=payload.size_bytes,
        checksum_sha256=payload.checksum_sha256,
        status="pending_upload",
    )
    db.add(upload)
    record_event(
        db, action="upload.created", resource_type="upload", outcome="success",
        actor_user_id=identity.user.id, actor_type="user", tenant_id=tenant_id,
        resource_id=upload.id, request_id=request.headers.get("x-request-id"),
    )
    db.commit()
    response.headers["Cache-Control"] = "no-store"
    return UploadCreateResponse(upload_id=upload.id)


@router.put("/{upload_id}/content", response_model=UploadResponse)
@measure_operation("upload.content_transfer_validation_storage")
async def upload_content(
    tenant_id: UUID,
    upload_id: UUID,
    request: Request,
    _origin: None = Depends(require_trusted_origin),
    identity: AuthenticatedUser = Depends(get_authenticated_user),
    db: Session = Depends(get_tenant_db_for_path),
) -> UploadResponse:
    upload = db.scalar(select(UploadObject).where(UploadObject.id == upload_id, UploadObject.tenant_id == tenant_id))
    if upload is None:
        raise HTTPException(status_code=404, detail="Upload not found")
    if upload.status != "pending_upload":
        raise HTTPException(status_code=409, detail="Upload is not awaiting content")
    content_length = request.headers.get("content-length")
    if content_length and (not content_length.isdigit() or int(content_length) != upload.expected_bytes):
        raise HTTPException(status_code=422, detail="Uploaded size does not match the declared size")
    body = bytearray()
    async for chunk in request.stream():
        body.extend(chunk)
        if len(body) > settings.UPLOAD_MAX_BYTES or len(body) > upload.expected_bytes:
            raise HTTPException(status_code=413, detail="Upload exceeds the configured size limit")
    try:
        asset_id = store_upload(tenant_id, upload.id, upload.content_type, upload.expected_bytes,
                                upload.checksum_sha256, body)
    except InvalidUpload as exc:
        upload.status = "rejected"
        record_event(db, action="upload.validation_failed", resource_type="upload", outcome="failure",
                     actor_user_id=identity.user.id, actor_type="user", tenant_id=tenant_id,
                     resource_id=upload.id, reason_code="invalid_upload", request_id=request.headers.get("x-request-id"))
        db.commit()
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except StorageUnavailable as exc:
        raise HTTPException(status_code=503, detail="Private upload storage is unavailable") from exc
    upload.storage_key = asset_id
    db.commit()
    return UploadResponse(upload_id=upload.id, status=upload.status)


@router.get("", response_model=list[EncounterUploadResponse])
def list_encounter_uploads(
    tenant_id: UUID,
    encounter_id: UUID = Query(),
    identity: AuthenticatedUser = Depends(get_authenticated_user),
    db: Session = Depends(get_tenant_db_for_path),
) -> list[EncounterUploadResponse]:
    encounter = db.scalar(select(Encounter).where(
        Encounter.id == encounter_id,
        Encounter.tenant_id == tenant_id,
    ))
    if encounter is None:
        raise HTTPException(status_code=404, detail="Encounter not found")
    uploads = db.scalars(select(UploadObject).where(
        UploadObject.tenant_id == tenant_id,
        UploadObject.encounter_id == encounter_id,
    ).order_by(UploadObject.created_at.asc())).all()
    upload_ids = [upload.id for upload in uploads]
    scan_jobs = {
        job.upload_id: job
        for job in db.scalars(select(UploadScanJob).where(
            UploadScanJob.tenant_id == tenant_id,
            UploadScanJob.upload_id.in_(upload_ids),
        )).all()
    } if upload_ids else {}
    return [
        EncounterUploadResponse(
            upload_id=upload.id,
            encounter_id=encounter_id,
            original_filename=upload.original_filename or "Uploaded document",
            content_type=upload.content_type,
            expected_bytes=upload.expected_bytes,
            status=upload.status,
            processing_eligible=(upload.status in ("ready", "clean", "policy_exempt") or
                                 (upload.status == "quarantined" and not settings.MALWARE_SCANNING_ENABLED)),
            created_at=upload.created_at,
            scan_job_status=(scan_jobs[upload.id].status if upload.id in scan_jobs else None),
            scan_attempt_count=(scan_jobs[upload.id].attempt_count if upload.id in scan_jobs else None),
            scan_max_attempts=(scan_jobs[upload.id].max_attempts if upload.id in scan_jobs else None),
            scan_error_code=(scan_jobs[upload.id].last_error_code if upload.id in scan_jobs else None),
        )
        for upload in uploads
    ]


def _commit_upload_change(db: Session) -> None:
    try:
        db.commit()
    except SQLAlchemyError as exc:
        db.rollback()
        raise HTTPException(status_code=503, detail="Upload completion could not be saved") from exc


@router.post("/{upload_id}/complete", response_model=UploadResponse)
@measure_operation("upload.completion_validation")
def complete_upload(
    tenant_id: UUID,
    upload_id: UUID,
    request: Request,
    _origin: None = Depends(require_trusted_origin),
    identity: AuthenticatedUser = Depends(get_authenticated_user),
    db: Session = Depends(get_tenant_db_for_path),
) -> UploadResponse:
    upload = db.scalar(
        select(UploadObject).where(UploadObject.id == upload_id, UploadObject.tenant_id == tenant_id)
    )
    if upload is None:
        raise HTTPException(status_code=404, detail="Upload not found")
    if upload.status != "pending_upload":
        raise HTTPException(status_code=409, detail="Upload is not awaiting completion")
    try:
        if upload.storage_key.startswith("pending/"):
            raise InvalidUpload("Upload content has not been received")

        storage = get_upload_storage()
        storage.verify_uploaded_object(upload.storage_key, upload.content_type,
                                       upload.expected_bytes, upload.checksum_sha256)
    except InvalidUpload as exc:
        upload.status = "rejected"
        record_event(
            db, action="upload.validation_failed", resource_type="upload", outcome="failure",
            actor_user_id=identity.user.id, actor_type="user", tenant_id=tenant_id,
            resource_id=upload.id, reason_code="invalid_upload", request_id=request.headers.get("x-request-id"),
        )
        _commit_upload_change(db)
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except StorageUnavailable as exc:
        raise HTTPException(status_code=503, detail="Private upload storage is unavailable") from exc

    if settings.MALWARE_SCANNING_ENABLED:
        # Policy exempt: finalize storage key (move from quarantine to final location)
        # while keeping policy_exempt status. This ensures the extraction pipeline
        # can retrieve the document via the final R2 key.
        final_key = finalize_upload(upload.storage_key, tenant_id)
        upload.storage_key = final_key
        upload.status = "policy_exempt"
        record_event(
            db, action="upload.policy_exempt", resource_type="upload", outcome="success",
            actor_user_id=identity.user.id, actor_type="user", tenant_id=tenant_id,
            resource_id=upload.id, request_id=request.headers.get("x-request-id"),
        )
        # Do not enqueue scan job - policy exemption applies
    else:
        # Scanning disabled: verify and finalize immediately
        final_key = finalize_upload(upload.storage_key, tenant_id)
        upload.storage_key = final_key
        upload.status = "ready"
        record_event(
            db, action="upload.ready", resource_type="upload", outcome="success",
            actor_user_id=identity.user.id, actor_type="user", tenant_id=tenant_id,
            resource_id=upload.id, reason_code="scanning_disabled", request_id=request.headers.get("x-request-id"),
        )
    _commit_upload_change(db)
    return UploadResponse(upload_id=upload.id, status=upload.status)


@router.get("/{upload_id}", response_model=UploadResponse)
def get_upload(
    tenant_id: UUID,
    upload_id: UUID,
    identity: AuthenticatedUser = Depends(get_authenticated_user),
    db: Session = Depends(get_tenant_db_for_path),
) -> UploadResponse:
    upload = db.scalar(
        select(UploadObject).where(UploadObject.id == upload_id, UploadObject.tenant_id == tenant_id)
    )
    if upload is None:
        raise HTTPException(status_code=404, detail="Upload not found")
    return UploadResponse(upload_id=upload.id, status=upload.status)


@router.post("/{upload_id}/scan/retry", response_model=UploadResponse)
def retry_upload_scan(
    tenant_id: UUID,
    upload_id: UUID,
    request: Request,
    _origin: None = Depends(require_trusted_origin),
    identity: AuthenticatedUser = Depends(get_authenticated_user),
    db: Session = Depends(get_tenant_db_for_path),
) -> UploadResponse:
    """Requeue a quarantined upload after exhausted attempts; never clears quarantine."""
    upload = db.scalar(select(UploadObject).where(
        UploadObject.id == upload_id, UploadObject.tenant_id == tenant_id,
    ))
    if upload is None:
        raise HTTPException(status_code=404, detail="Upload not found")
    if not settings.MALWARE_SCANNING_ENABLED:
        raise HTTPException(status_code=409, detail="Malware scanning is disabled")
    if upload.status != "quarantined":
        raise HTTPException(status_code=409, detail="Only quarantined uploads can be rescanned")
    job = db.scalar(select(UploadScanJob).where(UploadScanJob.upload_id == upload.id).with_for_update())
    if job is None:
        enqueue_upload_scan(db, upload_id=upload.id, tenant_id=tenant_id)
    elif job.status == "failed":
        previous = job.status
        job.status = "queued"
        job.attempt_count = 0
        job.max_attempts = settings.MALWARE_SCAN_MAX_ATTEMPTS
        job.next_attempt_at = datetime.now(timezone.utc)
        job.locked_at = None
        job.lease_token = None
        job.last_error_code = None
        job.finished_at = None
        record_event(db, action="upload.scan_requeued", resource_type="upload", outcome="success",
                     actor_user_id=identity.user.id, actor_type="user", tenant_id=tenant_id,
                     resource_id=upload.id, previous_status=previous, new_status="queued",
                     request_id=request.headers.get("x-request-id"))
    db.commit()
    return UploadResponse(upload_id=upload.id, status=upload.status)


@router.get("/{upload_id}/download")
def download_upload(
    tenant_id: UUID,
    upload_id: UUID,
    request: Request,
    response: Response,
    identity: AuthenticatedUser = Depends(get_authenticated_user),
    db: Session = Depends(get_tenant_db_for_path),
) -> RawResponse:
    upload = db.scalar(
        select(UploadObject).where(UploadObject.id == upload_id, UploadObject.tenant_id == tenant_id)
    )
    if upload is None:
        raise HTTPException(status_code=404, detail="Upload not found")
    if upload.status not in ('clean', 'policy_exempt'):
        raise HTTPException(status_code=409, detail="Upload is not cleared for access")
    try:
        body = read_upload(upload.storage_key, upload.content_type, tenant_id)
    except StorageUnavailable as exc:
        raise HTTPException(status_code=503, detail="Private upload storage is unavailable") from exc
    record_event(
        db, action="upload.downloaded", resource_type="upload", outcome="success",
        actor_user_id=identity.user.id, actor_type="user", tenant_id=tenant_id,
        resource_id=upload.id, request_id=request.headers.get("x-request-id"),
    )
    db.commit()
    response.headers["Cache-Control"] = "no-store"
    filename = (upload.original_filename or "document").replace('"', "")
    return RawResponse(body, media_type=upload.content_type, headers={
        "Cache-Control": "no-store", "Content-Disposition": f'attachment; filename="{filename}"',
        "X-Content-Type-Options": "nosniff",
    })


@router.delete("/{upload_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_upload(
    tenant_id: UUID,
    upload_id: UUID,
    request: Request,
    _origin: None = Depends(require_trusted_origin),
    identity: AuthenticatedUser = Depends(get_authenticated_user),
    db: Session = Depends(get_tenant_db_for_path),
) -> Response:
    upload = db.scalar(select(UploadObject).where(UploadObject.id == upload_id, UploadObject.tenant_id == tenant_id))
    if upload is None:
        raise HTTPException(status_code=404, detail="Upload not found")
    if not upload.storage_key.startswith("pending/"):
        try:
            delete_upload_from_storage(upload.storage_key, upload.content_type, tenant_id)
        except StorageUnavailable as exc:
            raise HTTPException(status_code=503, detail="Private upload storage is unavailable") from exc
    record_event(db, action="upload.deleted", resource_type="upload", outcome="success",
                 actor_user_id=identity.user.id, actor_type="user", tenant_id=tenant_id,
                 resource_id=upload.id, request_id=request.headers.get("x-request-id"))
    db.delete(upload)
    db.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)
