import hashlib
from uuid import UUID, uuid4

from fastapi import APIRouter, Depends, File, Header, HTTPException, Response, UploadFile, status
from fastapi.responses import Response as RawResponse
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.authz import AuthenticatedUser, get_authenticated_user, require_trusted_origin
from app.db.dependencies import get_db
from app.models import Patient, Tenant, TenantMembership
from app.schemas.auth import PatientCreateRequest, PatientResponse
from app.services.otp import InvalidPhoneNumber, normalize_phone
from app.services.patient_photo_storage import CloudinaryPatientPhotoStorage, PATIENT_PHOTO_MAX_BYTES
from app.services.storage import InvalidUpload, StorageUnavailable

router = APIRouter(prefix="/v1/patients", tags=["patients"])


def _tenant_for_user(db: Session, identity: AuthenticatedUser) -> UUID:
    membership = db.scalar(
        select(TenantMembership)
        .join(Tenant, Tenant.id == TenantMembership.tenant_id)
        .where(
            TenantMembership.user_id == identity.user.id,
            TenantMembership.status == "active",
            Tenant.status == "active",
        )
        .order_by(TenantMembership.created_at.asc())
    )
    if membership is None:
        raise HTTPException(status_code=403, detail="No active user workspace")
    return membership.tenant_id


def _response(patient: Patient) -> PatientResponse:
    return PatientResponse(
        id=patient.id, patient_code=patient.patient_code, name=patient.name,
        phone=patient.phone, email=patient.email, created_at=patient.created_at,
        photo_url=f"/v1/patients/{patient.id}/photo" if patient.photo_asset_id else None,
    )


@router.get("", response_model=list[PatientResponse])
def list_patients(
    identity: AuthenticatedUser = Depends(get_authenticated_user),
    db: Session = Depends(get_db),
):
    tenant_id = _tenant_for_user(db, identity)
    rows = db.scalars(
        select(Patient)
        .where(Patient.tenant_id == tenant_id)
        .order_by(Patient.created_at.desc())
    ).all()
    return [_response(patient) for patient in rows]


@router.post("", response_model=PatientResponse, status_code=status.HTTP_201_CREATED)
def create_patient(
    payload: PatientCreateRequest,
    _origin: None = Depends(require_trusted_origin),
    identity: AuthenticatedUser = Depends(get_authenticated_user),
    db: Session = Depends(get_db),
):
    tenant_id = _tenant_for_user(db, identity)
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
    db: Session = Depends(get_db),
):
    tenant_id = _tenant_for_user(db, identity)
    patient = db.scalar(
        select(Patient).where(Patient.id == patient_id, Patient.tenant_id == tenant_id)
    )
    if patient is None:
        raise HTTPException(status_code=404, detail="Patient not found")
    return _response(patient)


def _tenant_patient(db: Session, identity: AuthenticatedUser, patient_id: UUID) -> Patient:
    tenant_id = _tenant_for_user(db, identity)
    patient = db.scalar(select(Patient).where(Patient.id == patient_id, Patient.tenant_id == tenant_id))
    if patient is None:
        raise HTTPException(status_code=404, detail="Patient not found")
    return patient


@router.post("/{patient_id}/photo", response_model=PatientResponse)
async def upload_patient_photo(
    patient_id: UUID,
    photo: UploadFile = File(...),
    _origin: None = Depends(require_trusted_origin),
    identity: AuthenticatedUser = Depends(get_authenticated_user),
    db: Session = Depends(get_db),
):
    patient = _tenant_patient(db, identity, patient_id)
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
    db: Session = Depends(get_db),
    if_none_match: str | None = Header(default=None, alias="If-None-Match"),
):
    patient = _tenant_patient(db, identity, patient_id)
    if not patient.photo_asset_id:
        raise HTTPException(status_code=404, detail="Patient photo not found")

    etag = '"' + hashlib.sha256(patient.photo_asset_id.encode()).hexdigest() + '"'
    headers = {
        "Cache-Control": "private, no-cache, must-revalidate",
        "ETag": etag,
        "Vary": "Cookie",
        "X-Content-Type-Options": "nosniff",
    }
    if if_none_match and any(
        value.strip() in {etag, "*", f"W/{etag}"}
        for value in if_none_match.split(",")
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
    db: Session = Depends(get_db),
):
    patient = _tenant_patient(db, identity, patient_id)
    if not patient.photo_asset_id:
        return Response(status_code=status.HTTP_204_NO_CONTENT)
    try:
        CloudinaryPatientPhotoStorage().delete_private_object(patient.photo_asset_id)
    except StorageUnavailable as exc:
        raise HTTPException(status_code=503, detail="Private photo storage is unavailable") from exc
    patient.photo_asset_id = None
    db.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)
