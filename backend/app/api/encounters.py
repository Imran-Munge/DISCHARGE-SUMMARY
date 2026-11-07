from datetime import datetime, timezone
from uuid import UUID, uuid4

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy import select, text
from sqlalchemy.orm import Session

from app.core.authz import (
    AuthenticatedUser,
    get_authenticated_user,
    get_tenant_db,
    get_tenant_id_from_db,
)
from app.models import DischargeSummary, Encounter, Patient, UploadObject
from app.schemas.ai_pipeline import PipelineResponse, map_pipeline_result
from app.schemas.encounters import EncounterCreate, EncounterResponse, EncounterUpdate, SummaryResponse
from app.services.ai.dependencies import get_pipeline_orchestrator
from app.services.ai.pipeline import PipelineOrchestrator
from app.services.audit import record_event

router = APIRouter(prefix="/v1", tags=["encounters"])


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
    patient = _patient(db, payload.patient_id)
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


def _patient(db: Session, patient_id: UUID) -> Patient:
    patient = db.scalar(select(Patient).where(Patient.id == patient_id))
    if patient is None:
        raise HTTPException(status_code=404, detail="Patient not found")
    return patient


@router.get("/patients/{patient_id}/encounters", response_model=list[EncounterResponse])
def list_patient_encounters(
    patient_id: UUID,
    identity: AuthenticatedUser = Depends(get_authenticated_user),
    db: Session = Depends(get_tenant_db),
):
    patient = _patient(db, patient_id)
    encounters = db.scalars(select(Encounter).where(
        Encounter.patient_id == patient.id
    ).order_by(Encounter.created_at.desc())).all()
    return [_response(encounter, patient) for encounter in encounters]


@router.get("/encounters/drafts", response_model=list[EncounterResponse])
def list_drafts(
    identity: AuthenticatedUser = Depends(get_authenticated_user),
    db: Session = Depends(get_tenant_db),
):
    encounters = db.scalars(select(Encounter).join(DischargeSummary).where(
        DischargeSummary.status.in_(("draft", "in_review")),
    ).order_by(Encounter.updated_at.desc())).all()
    return [_response(encounter, db.get(Patient, encounter.patient_id)) for encounter in encounters]


@router.get("/encounters/{encounter_id}", response_model=EncounterResponse)
def get_encounter(
    encounter_id: UUID,
    identity: AuthenticatedUser = Depends(get_authenticated_user),
    db: Session = Depends(get_tenant_db),
):
    tenant_id = db.info.get("tenant_id") or get_tenant_id_from_db(db, identity.user.id)
    encounter = _get(db, encounter_id, tenant_id)
    return _response(encounter, db.get(Patient, encounter.patient_id))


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

    # Never allow pipeline processing to overwrite an approved summary.
    if encounter.summary and encounter.summary.status == "approved":
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="An approved summary cannot be regenerated",
        )

    # Run the AI pipeline. It handles per-source failures gracefully.
    try:
        result = orchestrator.process_encounter(
            db=db,
            tenant_id=tenant_id,
            encounter_id=encounter_id,
        )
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


@router.patch("/encounters/{encounter_id}", response_model=EncounterResponse)
def update_encounter(
    encounter_id: UUID,
    payload: EncounterUpdate,
    identity: AuthenticatedUser = Depends(get_authenticated_user),
    db: Session = Depends(get_tenant_db),
):
    encounter = _get(db, encounter_id)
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
                 actor_user_id=identity.user.id, actor_type="user", tenant_id=encounter.tenant_id, resource_id=encounter.id)
    db.commit()
    db.refresh(encounter)
    if summary: db.refresh(summary)
    return _response(encounter, patient)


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
    # Delete associated uploads for this encounter in this tenant
    uploads = db.scalars(
        select(UploadObject).where(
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
                 actor_user_id=identity.user.id, actor_type="user", tenant_id=encounter.tenant_id, resource_id=encounter_id)
    db.commit()


@router.delete("/encounters/drafts", status_code=status.HTTP_200_OK)
def delete_all_drafts(
    identity: AuthenticatedUser = Depends(get_authenticated_user),
    db: Session = Depends(get_tenant_db),
):
    """Delete all draft encounters for the current tenant. Returns count of deleted drafts."""
    tenant_id = db.info.get("tenant_id") or get_tenant_id_from_db(db, identity.user.id)
    # Find all draft encounters for this tenant
    draft_encounters = db.scalars(select(Encounter).join(DischargeSummary).where(
        DischargeSummary.status.in_(("draft", "in_review")),
        Encounter.tenant_id == tenant_id,
    )).all()
    deleted_count = 0
    for encounter in draft_encounters:
        # Delete associated uploads
        uploads = db.scalars(
            select(UploadObject).where(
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
                     actor_user_id=identity.user.id, actor_type="user", tenant_id=encounter.tenant_id)
    db.commit()
    return {"deleted_count": deleted_count}
