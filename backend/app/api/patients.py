from uuid import UUID, uuid4

from fastapi import APIRouter, Depends, HTTPException, Request, Response, status
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.authz import AuthenticatedUser, get_authenticated_user, require_trusted_origin
from app.db.dependencies import get_db
from app.models import Patient, Tenant, TenantMembership
from app.schemas.auth import PatientCreateRequest, PatientResponse
from app.services.otp import InvalidPhoneNumber, normalize_phone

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
