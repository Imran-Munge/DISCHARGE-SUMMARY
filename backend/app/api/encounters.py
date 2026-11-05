from datetime import datetime, timezone
from uuid import UUID, uuid4

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.authz import AuthenticatedUser, get_authenticated_user
from app.db.dependencies import get_db
from app.models import DischargeSummary, Encounter, Patient, Tenant, TenantMembership, UploadObject
from app.schemas.encounters import EncounterCreate, EncounterResponse, EncounterUpdate, SummaryResponse
from app.services.audit import record_event

router = APIRouter(prefix="/v1", tags=["encounters"])


def _tenant_id(db: Session, identity: AuthenticatedUser) -> UUID:
    membership = db.scalar(
        select(TenantMembership)
        .join(Tenant, Tenant.id == TenantMembership.tenant_id)
        .where(TenantMembership.user_id == identity.user.id, TenantMembership.status == "active")
        .where(Tenant.status == "active")
        .order_by(TenantMembership.created_at.asc())
    )
    if membership is None:
        raise HTTPException(status_code=403, detail="No active hospital workspace")
    return membership.tenant_id


def _patient(db: Session, patient_id: UUID, tenant_id: UUID) -> Patient:
    patient = db.scalar(select(Patient).where(Patient.id == patient_id, Patient.tenant_id == tenant_id))
    if patient is None:
        raise HTTPException(status_code=404, detail="Patient not found")
    return patient


def _response(encounter: Encounter, patient: Patient | None = None) -> EncounterResponse:
    patient = patient or encounter_patient(encounter, db=None)
    summary = encounter.summary
    return EncounterResponse(
        id=encounter.id, tenant_id=encounter.tenant_id,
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


def _get(db: Session, encounter_id: UUID, tenant_id: UUID) -> Encounter:
    encounter = db.scalar(
        select(Encounter).where(Encounter.id == encounter_id, Encounter.tenant_id == tenant_id)
    )
    if encounter is None:
        raise HTTPException(status_code=404, detail="Encounter not found")
    return encounter


def _generate_number(db: Session, tenant_id: UUID) -> str:
    year = datetime.now(timezone.utc).year
    prefix = f"ENC-{year}-"
    while True:
        candidate = prefix + uuid4().hex[:8].upper()
        exists = db.scalar(select(Encounter.id).where(Encounter.tenant_id == tenant_id, Encounter.encounter_number == candidate))
        if not exists:
            return candidate


@router.post("/encounters", response_model=EncounterResponse, status_code=status.HTTP_201_CREATED)
def create_encounter(payload: EncounterCreate, identity: AuthenticatedUser = Depends(get_authenticated_user), db: Session = Depends(get_db)):
    tenant_id = _tenant_id(db, identity)
    patient = _patient(db, payload.patient_id, tenant_id)
    encounter = Encounter(
        tenant_id=tenant_id, patient_id=patient.id, encounter_number=_generate_number(db, tenant_id),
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


@router.get("/patients/{patient_id}/encounters", response_model=list[EncounterResponse])
def list_patient_encounters(patient_id: UUID, identity: AuthenticatedUser = Depends(get_authenticated_user), db: Session = Depends(get_db)):
    tenant_id = _tenant_id(db, identity)
    patient = _patient(db, patient_id, tenant_id)
    encounters = db.scalars(select(Encounter).where(
        Encounter.patient_id == patient.id, Encounter.tenant_id == tenant_id
    ).order_by(Encounter.created_at.desc())).all()
    return [_response(encounter, patient) for encounter in encounters]


@router.get("/encounters/drafts", response_model=list[EncounterResponse])
def list_drafts(identity: AuthenticatedUser = Depends(get_authenticated_user), db: Session = Depends(get_db)):
    tenant_id = _tenant_id(db, identity)
    encounters = db.scalars(select(Encounter).join(DischargeSummary).where(
        Encounter.tenant_id == tenant_id,
        DischargeSummary.status.in_(("draft", "in_review")),
    ).order_by(Encounter.updated_at.desc())).all()
    return [_response(encounter, db.get(Patient, encounter.patient_id)) for encounter in encounters]


@router.get("/encounters/{encounter_id}", response_model=EncounterResponse)
def get_encounter(encounter_id: UUID, identity: AuthenticatedUser = Depends(get_authenticated_user), db: Session = Depends(get_db)):
    tenant_id = _tenant_id(db, identity)
    encounter = _get(db, encounter_id, tenant_id)
    return _response(encounter, db.get(Patient, encounter.patient_id))


@router.patch("/encounters/{encounter_id}", response_model=EncounterResponse)
def update_encounter(encounter_id: UUID, payload: EncounterUpdate, identity: AuthenticatedUser = Depends(get_authenticated_user), db: Session = Depends(get_db)):
    tenant_id = _tenant_id(db, identity)
    encounter = _get(db, encounter_id, tenant_id)
    patient = db.get(Patient, encounter.patient_id)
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
                 actor_user_id=identity.user.id, actor_type="user", tenant_id=tenant_id, resource_id=encounter.id)
    db.commit()
    db.refresh(encounter)
    if summary: db.refresh(summary)
    return _response(encounter, patient)


@router.delete("/encounters/{encounter_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_encounter(encounter_id: UUID, identity: AuthenticatedUser = Depends(get_authenticated_user), db: Session = Depends(get_db)):
    """Delete a draft encounter and its associated summary/uploads. Only drafts can be deleted."""
    tenant_id = _tenant_id(db, identity)
    encounter = _get(db, encounter_id, tenant_id)
    summary = encounter.summary
    if summary and summary.status not in ("draft", "in_review"):
        raise HTTPException(status_code=409, detail="Only draft summaries can be deleted")
    # Delete associated uploads for this encounter in this tenant
    uploads = db.scalars(
        select(UploadObject).where(
            UploadObject.tenant_id == tenant_id,
            UploadObject.encounter_id == encounter_id
        )
    ).all()
    for upload in uploads:
        db.delete(upload)
    # Delete the summary (cascades via relationship)
    if summary:
        db.delete(summary)
    # Delete the encounter
    db.delete(encounter)
    record_event(db, action="encounter.delete", resource_type="encounter", outcome="success",
                 actor_user_id=identity.user.id, actor_type="user", tenant_id=tenant_id, resource_id=encounter_id)
    db.commit()


@router.delete("/encounters/drafts", status_code=status.HTTP_200_OK)
def delete_all_drafts(identity: AuthenticatedUser = Depends(get_authenticated_user), db: Session = Depends(get_db)):
    """Delete all draft encounters for the current tenant. Returns count of deleted drafts."""
    tenant_id = _tenant_id(db, identity)
    # Find all draft/in_review encounters for this tenant
    draft_encounters = db.scalars(select(Encounter).join(DischargeSummary).where(
        Encounter.tenant_id == tenant_id,
        DischargeSummary.status.in_(("draft", "in_review"))
    )).all()
    deleted_count = 0
    for encounter in draft_encounters:
        # Delete associated uploads
        uploads = db.scalars(
            select(UploadObject).where(
                UploadObject.tenant_id == tenant_id,
                UploadObject.encounter_id == encounter.id
            )
        ).all()
        for upload in uploads:
            db.delete(upload)
        # Delete summary
        summary = encounter.summary
        if summary:
            db.delete(summary)
        # Delete encounter
        db.delete(encounter)
        deleted_count += 1
    if deleted_count > 0:
        record_event(db, action="encounter.delete_all_drafts", resource_type="encounter", outcome="success",
                     actor_user_id=identity.user.id, actor_type="user", tenant_id=tenant_id)
    db.commit()
    return {"deleted_count": deleted_count}
