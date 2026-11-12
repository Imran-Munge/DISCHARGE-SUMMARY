import hashlib
from datetime import datetime, timezone
from uuid import UUID, uuid4

from fastapi import APIRouter, Depends, File, Header, HTTPException, Request, Response, UploadFile, status
from fastapi.responses import Response as RawResponse
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.authz import (
    AuthenticatedUser,
    get_authenticated_user,
    get_tenant_db,
    get_tenant_id_from_db,
    require_trusted_origin,
)
from app.models import DischargeSummary, Encounter, Patient, ProcessingJob
from app.schemas.auth import PatientCreateRequest, PatientResponse
from app.services.otp import InvalidPhoneNumber, normalize_phone
from app.services.patient_photo_storage import CloudinaryPatientPhotoStorage, PATIENT_PHOTO_MAX_BYTES
from app.services.storage import InvalidUpload, StorageUnavailable
from app.services.audit import record_event

router = APIRouter(prefix="/v1/patients", tags=["patients"])


def _response(
    patient: Patient,
    *,
    has_active_encounter: bool = False,
    has_summary: bool = False,
    has_draft: bool = False,
) -> PatientResponse:
    return PatientResponse(
        id=patient.id,
        patient_code=patient.patient_code,
        name=patient.name,
        phone=patient.phone,
        email=patient.email,
        created_at=patient.created_at,
        photo_url=(
            f"/v1/patients/{patient.id}/photo?v={hashlib.sha256(patient.photo_asset_id.encode()).hexdigest()[:12]}"
            if patient.photo_asset_id
            else None
        ),
        archived_at=patient.archived_at,
        has_active_encounter=has_active_encounter,
        has_summary=has_summary,
        has_draft=has_draft,
    )


@router.get("", response_model=list[PatientResponse])
def list_patients(
    identity: AuthenticatedUser = Depends(get_authenticated_user),
    db: Session = Depends(get_tenant_db),
):
    tenant_id = db.info.get("tenant_id") or get_tenant_id_from_db(db, identity.user.id)
    has_active_encounter = (
        select(Encounter.id)
        .where(
            Encounter.patient_id == Patient.id,
            Encounter.tenant_id == tenant_id,
            Encounter.status.notin_(("discharged", "closed", "cancelled")),
        )
        .exists()
    )
    has_summary = (
        select(DischargeSummary.id)
        .where(DischargeSummary.patient_id == Patient.id, DischargeSummary.tenant_id == tenant_id)
        .exists()
    )
    has_draft = (
        select(DischargeSummary.id)
        .where(
            DischargeSummary.patient_id == Patient.id,
            DischargeSummary.tenant_id == tenant_id,
            DischargeSummary.status.in_(("draft", "in_review")),
        )
        .exists()
    )
    rows = db.execute(
        select(Patient, has_active_encounter, has_summary, has_draft)
        .where(Patient.tenant_id == tenant_id, Patient.archived_at.is_(None))
        .order_by(Patient.created_at.desc())
    ).all()
    return [
        _response(patient, has_active_encounter=active, has_summary=summary, has_draft=draft)
        for patient, active, summary, draft in rows
    ]


@router.get("/archived", response_model=list[PatientResponse])
def list_archived_patients(
    identity: AuthenticatedUser = Depends(get_authenticated_user),
    db: Session = Depends(get_tenant_db),
):
    tenant_id = db.info.get("tenant_id") or get_tenant_id_from_db(db, identity.user.id)
    rows = db.scalars(
        select(Patient)
        .where(Patient.tenant_id == tenant_id, Patient.archived_at.is_not(None))
        .order_by(Patient.archived_at.desc())
    ).all()
    return [_response(patient) for patient in rows]


def _get_tenant_patient_record(db: Session, patient_id: UUID, tenant_id: UUID, *, lock: bool = False) -> Patient:
    query = select(Patient).where(Patient.id == patient_id, Patient.tenant_id == tenant_id)
    if lock:
        query = query.with_for_update()
    patient = db.scalar(query)
    if patient is None:
        raise HTTPException(status_code=404, detail="Patient not found")
    return patient


@router.post("/{patient_id}/archive", response_model=PatientResponse)
def archive_patient(
    patient_id: UUID,
    request: Request,
    _origin: None = Depends(require_trusted_origin),
    identity: AuthenticatedUser = Depends(get_authenticated_user),
    db: Session = Depends(get_tenant_db),
):
    tenant_id = db.info.get("tenant_id") or get_tenant_id_from_db(db, identity.user.id)
    patient = _get_tenant_patient_record(db, patient_id, tenant_id, lock=True)
    if patient.archived_at is None:
        active_job = db.scalar(
            select(ProcessingJob.id)
            .join(Encounter, Encounter.id == ProcessingJob.encounter_id)
            .where(
                Encounter.patient_id == patient.id,
                Encounter.tenant_id == tenant_id,
                ProcessingJob.tenant_id == tenant_id,
                ProcessingJob.status.in_(("queued", "running")),
            )
            .limit(1)
        )
        if active_job is not None:
            raise HTTPException(status_code=409, detail="This patient has an encounter being processed. Try archiving again after processing finishes.")
        patient.archived_at = datetime.now(timezone.utc)
        record_event(
            db, action="patient.archive", resource_type="patient", outcome="success",
            actor_user_id=identity.user.id, actor_type="user", tenant_id=tenant_id,
            resource_id=patient.id, previous_status="active", new_status="archived",
            request_id=request.headers.get("x-request-id"),
        )
        db.commit()
        db.refresh(patient)
    return _response(patient)


@router.post("/{patient_id}/restore", response_model=PatientResponse)
def restore_patient(
    patient_id: UUID,
    request: Request,
    _origin: None = Depends(require_trusted_origin),
    identity: AuthenticatedUser = Depends(get_authenticated_user),
    db: Session = Depends(get_tenant_db),
):
    tenant_id = db.info.get("tenant_id") or get_tenant_id_from_db(db, identity.user.id)
    patient = _get_tenant_patient_record(db, patient_id, tenant_id, lock=True)
    if patient.archived_at is not None:
        patient.archived_at = None
        record_event(
            db, action="patient.restore", resource_type="patient", outcome="success",
            actor_user_id=identity.user.id, actor_type="user", tenant_id=tenant_id,
            resource_id=patient.id, previous_status="archived", new_status="active",
            request_id=request.headers.get("x-request-id"),
        )
        db.commit()
        db.refresh(patient)
    return _response(patient)


@router.post("", response_model=PatientResponse, status_code=status.HTTP_201_CREATED)
def create_patient(
    payload: PatientCreateRequest,
    _origin: None = Depends(require_trusted_origin),
    identity: AuthenticatedUser = Depends(get_authenticated_user),
    db: Session = Depends(get_tenant_db),
):
    tenant_id = db.info.get("tenant_id") or get_tenant_id_from_db(db, identity.user.id)
    try:
        phone = normalize_phone(payload.phone)
    except InvalidPhoneNumber as exc:
        raise HTTPException(status_code=422, detail="Enter a valid mobile number with country code") from exc
    patient = Patient(
        tenant_id=tenant_id,
        owner_user_id=identity.user.id,
        patient_code=f"PT-{uuid4().hex[:10].upper()}",
        name=payload.name.strip(),
        phone=phone,
        email=str(payload.email).strip().lower() if payload.email else None,
    )
    db.add(patient)
    db.commit()
    db.refresh(patient)
    return _response(patient)


@router.get("/{patient_id}", response_model=PatientResponse)
def get_patient(
    patient_id: UUID,
    identity: AuthenticatedUser = Depends(get_authenticated_user),
    db: Session = Depends(get_tenant_db),
):
    tenant_id = db.info.get("tenant_id") or get_tenant_id_from_db(db, identity.user.id)
    patient = db.scalar(
        select(Patient).where(
            Patient.id == patient_id,
            Patient.tenant_id == tenant_id,
        )
    )
    if patient is None:
        raise HTTPException(status_code=404, detail="Patient not found")
    return _response(patient)


def _tenant_patient(db: Session, patient_id: UUID, identity: AuthenticatedUser) -> Patient:
    tenant_id = db.info.get("tenant_id") or get_tenant_id_from_db(db, identity.user.id)
    patient = db.scalar(
        select(Patient).where(
            Patient.id == patient_id,
            Patient.tenant_id == tenant_id,
        )
    )
    if patient is None:
        raise HTTPException(status_code=404, detail="Patient not found")
    return patient


@router.post("/{patient_id}/photo", response_model=PatientResponse)
async def upload_patient_photo(
    patient_id: UUID,
    photo: UploadFile = File(...),
    _origin: None = Depends(require_trusted_origin),
    identity: AuthenticatedUser = Depends(get_authenticated_user),
    db: Session = Depends(get_tenant_db),
):
    patient = _tenant_patient(db, patient_id, identity)
    content_type = (photo.content_type or "").lower().split(";", 1)[0].strip()
    if content_type not in {"image/jpeg", "image/png", "image/webp"}:
        raise HTTPException(status_code=422, detail="Use a JPEG, PNG, or WebP image")
    body = await photo.read(PATIENT_PHOTO_MAX_BYTES + 1)
    if len(body) > PATIENT_PHOTO_MAX_BYTES:
        raise HTTPException(status_code=413, detail="Photo exceeds the 5 MB size limit")
    try:
        CloudinaryPatientPhotoStorage.validate_patient_photo(content_type, body)
        storage = CloudinaryPatientPhotoStorage()
        asset_id = storage.store_patient_photo(patient.tenant_id, patient.id, content_type, body)
    except InvalidUpload as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except StorageUnavailable as exc:
        raise HTTPException(status_code=503, detail="Private photo storage is unavailable") from exc
    old_asset_id = patient.photo_asset_id
    patient.photo_asset_id = asset_id
    db.commit()
    db.refresh(patient)
    if old_asset_id:
        try:
            storage.delete_private_object(old_asset_id)
        except StorageUnavailable:
            pass
    return _response(patient)


@router.get("/{patient_id}/photo")
def get_patient_photo(
    patient_id: UUID,
    identity: AuthenticatedUser = Depends(get_authenticated_user),
    db: Session = Depends(get_tenant_db),
    if_none_match: str | None = Header(default=None, alias="If-None-Match"),
):
    patient = _tenant_patient(db, patient_id, identity)
    if not patient.photo_asset_id:
        raise HTTPException(status_code=404, detail="Patient photo not found")

    etag = '"' + hashlib.sha256(patient.photo_asset_id.encode()).hexdigest() + '"'
    headers = {
        "Cache-Control": "private, max-age=300, must-revalidate",
        "ETag": etag,
        "Vary": "Cookie",
        "X-Content-Type-Options": "nosniff",
    }
    if if_none_match:
        if_none_match_str = (
            if_none_match if isinstance(if_none_match, str) else str(if_none_match)
        )
        if any(
            value.strip() in {etag, "*", f"W/{etag}"}
            for value in if_none_match_str.split(",")
        ):
            return Response(status_code=status.HTTP_304_NOT_MODIFIED, headers=headers)

    try:
        body, content_type = CloudinaryPatientPhotoStorage().read_private_object(patient.photo_asset_id)
    except InvalidUpload as exc:
        raise HTTPException(status_code=422, detail="Stored patient photo is invalid") from exc
    except StorageUnavailable as exc:
        raise HTTPException(status_code=503, detail="Private photo storage is unavailable") from exc
    return RawResponse(body, media_type=content_type, headers=headers)


@router.delete("/{patient_id}/photo", status_code=status.HTTP_204_NO_CONTENT)
def delete_patient_photo(
    patient_id: UUID,
    _origin: None = Depends(require_trusted_origin),
    identity: AuthenticatedUser = Depends(get_authenticated_user),
    db: Session = Depends(get_tenant_db),
):
    patient = _tenant_patient(db, patient_id, identity)
    if not patient.photo_asset_id:
        return Response(status_code=status.HTTP_204_NO_CONTENT)
    try:
        CloudinaryPatientPhotoStorage().delete_private_object(patient.photo_asset_id)
    except StorageUnavailable as exc:
        raise HTTPException(status_code=503, detail="Private photo storage is unavailable") from exc
    patient.photo_asset_id = None
    db.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)
