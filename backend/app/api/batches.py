from datetime import datetime, timezone
from uuid import UUID, uuid4

from fastapi import APIRouter, Depends, HTTPException, Query, Request, status
from sqlalchemy import select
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
    DischargeSummary,
    Encounter,
    Patient,
    PatientBatch,
    PatientBatchItem,
)
from app.schemas.batches import (
    BatchEncounterSummary,
    BatchPatientSummary,
    PatientBatchCreateRequest,
    PatientBatchItemResponse,
    PatientBatchResponse,
)
from app.services.audit import record_event


router = APIRouter(prefix="/v1/batches", tags=["patient-batches"])
MAX_PATIENTS_PER_BATCH = 5
ACTIVE_ENCOUNTER_STATUSES = ("draft", "in_progress")
NON_REUSABLE_SUMMARY_STATUSES = ("in_review", "approved", "finalized")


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

    items = [
        PatientBatchItemResponse(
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
            created_at=item.created_at,
        )
        for item, patient, encounter in rows
    ]
    return PatientBatchResponse(
        id=batch.id,
        status=batch.status,
        patient_count=len(items),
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

    Every batch item references exactly one patient and one encounter.
    If a patient has an active encounter, the caller must explicitly select
    its encounter_id. If no active encounter exists, a new encounter and
    standard draft summary are created transactionally.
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

    # Validate the entire selection before creating any rows. This prevents a
    # partially-created batch if one patient or encounter is invalid.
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

        if selection.encounter_id is not None:
            encounter = db.scalar(
                select(Encounter)
                .where(
                    Encounter.id == selection.encounter_id,
                    Encounter.tenant_id == tenant_id,
                    Encounter.patient_id == patient.id,
                )
                .with_for_update()
            )
            if encounter is None:
                raise HTTPException(status_code=404, detail="Encounter not found for this patient")
            if encounter.status not in ACTIVE_ENCOUNTER_STATUSES:
                raise HTTPException(
                    status_code=status.HTTP_409_CONFLICT,
                    detail="Only an active encounter can be added to a new batch.",
                )
            if encounter.summary and encounter.summary.status in NON_REUSABLE_SUMMARY_STATUSES:
                raise HTTPException(
                    status_code=status.HTTP_409_CONFLICT,
                    detail="An encounter already under review, approved, or finalized cannot be added to a new batch.",
                )
            existing_batch_item = db.scalar(
                select(PatientBatchItem.id)
                .join(PatientBatch, PatientBatch.id == PatientBatchItem.batch_id)
                .where(
                    PatientBatchItem.tenant_id == tenant_id,
                    PatientBatchItem.encounter_id == encounter.id,
                    PatientBatch.status.in_(("created", "queued", "processing")),
                )
                .limit(1)
            )
            if existing_batch_item is not None:
                raise HTTPException(
                    status_code=status.HTTP_409_CONFLICT,
                    detail="This encounter is already included in an active batch.",
                )
            plans.append(
                {
                    "patient": patient,
                    "encounter": encounter,
                    "encounter_created": False,
                    "create_summary": encounter.summary is None,
                }
            )
            continue

        active_encounters = db.scalars(
            select(Encounter)
            .where(
                Encounter.tenant_id == tenant_id,
                Encounter.patient_id == patient.id,
                Encounter.status.in_(ACTIVE_ENCOUNTER_STATUSES),
            )
            .order_by(Encounter.updated_at.desc(), Encounter.id.desc())
            .with_for_update()
        ).all()
        if active_encounters:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail={
                    "code": "ACTIVE_ENCOUNTER_SELECTION_REQUIRED",
                    "message": "Select the active encounter that belongs to this admission before creating the batch.",
                    "patient_id": str(patient.id),
                    "encounter_ids": [str(encounter.id) for encounter in active_encounters],
                },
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
    db.commit()
    db.refresh(batch)
    return _batch_response(db, batch, tenant_id)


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
