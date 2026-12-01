from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Literal
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import func, select, text
from sqlalchemy.orm import Session

from app.core.authz import AuthenticatedUser, get_authenticated_user, get_tenant_db, get_tenant_id_from_db
from app.models import AuditEvent, DischargeSummary, DraftVersion, Encounter, GeneratedPDF, Patient
from app.schemas.dashboard import (
    CompletedSummariesResponse,
    DashboardStats,
    RecentEncounter,
    RecentPatient,
    TrendPoint,
)

router = APIRouter(prefix="/v1/dashboard", tags=["dashboard"])


@router.get("/completed-summaries", response_model=CompletedSummariesResponse)
def completed_summaries(
    q: str | None = Query(None, max_length=120),
    date_range: Literal["all", "7d", "30d", "90d"] = Query("all"),
    page: int = Query(1, ge=1),
    page_size: int = Query(5, ge=1, le=100),
    identity: AuthenticatedUser = Depends(get_authenticated_user),
    db: Session = Depends(get_tenant_db),
) -> CompletedSummariesResponse:
    """List tenant-scoped, finalized summaries with a completed stored PDF."""
    tenant_id = db.info.get("tenant_id") or get_tenant_id_from_db(db, identity.user.id)
    latest_version_id = (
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
    completed_pdf = select(GeneratedPDF.id).where(
        GeneratedPDF.tenant_id == tenant_id,
        GeneratedPDF.encounter_id == Encounter.id,
        GeneratedPDF.draft_version_id == latest_version_id,
        GeneratedPDF.status == "completed",
    ).exists()
    finalization_recorded = select(AuditEvent.id).where(
        AuditEvent.tenant_id == tenant_id,
        AuditEvent.resource_id == Encounter.id,
        AuditEvent.action == "encounter.summary.finalized",
        AuditEvent.outcome == "success",
    ).exists()

    statement = (
        select(
            Encounter.id.label("encounter_id"),
            latest_version_id.label("draft_version_id"),
            Encounter.encounter_number,
            Patient.patient_code,
            Patient.name.label("patient_name"),
            DraftVersion.finalized_at,
        )
        .select_from(Encounter)
        .join(Patient, (Patient.id == Encounter.patient_id) & (Patient.tenant_id == tenant_id))
        .join(
            DischargeSummary,
            (DischargeSummary.encounter_id == Encounter.id)
            & (DischargeSummary.tenant_id == tenant_id)
            & (DischargeSummary.status == "finalized"),
        )
        .join(DraftVersion, DraftVersion.id == latest_version_id)
        .where(
            Encounter.tenant_id == tenant_id,
            completed_pdf,
            finalization_recorded,
        )
    )

    if q and q.strip():
        term = f"%{q.strip()}%"
        statement = statement.where(
            Patient.name.ilike(term)
            | Patient.patient_code.ilike(term)
            | Encounter.encounter_number.ilike(term)
        )
    if date_range != "all":
        days = int(date_range.removesuffix("d"))
        statement = statement.where(
            DraftVersion.finalized_at >= datetime.now(timezone.utc) - timedelta(days=days)
        )

    total = db.scalar(select(func.count()).select_from(statement.order_by(None).subquery())) or 0
    rows = db.execute(
        statement.order_by(DraftVersion.finalized_at.desc(), Encounter.id)
        .offset((page - 1) * page_size)
        .limit(page_size)
    ).all()
    return CompletedSummariesResponse(
        items=[
            {
                "encounter_id": str(row.encounter_id),
                "draft_version_id": str(row.draft_version_id),
                "encounter_number": row.encounter_number,
                "patient_code": row.patient_code,
                "patient_name": row.patient_name,
                "finalized_at": row.finalized_at,
            }
            for row in rows
        ],
        total=total,
        page=page,
        page_size=page_size,
    )


@router.get("/stats", response_model=DashboardStats)
def dashboard_stats(
    identity: AuthenticatedUser = Depends(get_authenticated_user),
    db: Session = Depends(get_tenant_db),
) -> DashboardStats:
    tenant_id = db.info.get("tenant_id") or get_tenant_id_from_db(db, identity.user.id)
    now = datetime.now(timezone.utc)
    month_start = now.replace(day=1, hour=0, minute=0, second=0, microsecond=0)

    stats = db.execute(
        select(
            select(func.count(Patient.id))
            .where(Patient.tenant_id == tenant_id)
            .scalar_subquery()
            .label("total_patients"),
            select(func.count(Encounter.id))
            .where(Encounter.tenant_id == tenant_id)
            .scalar_subquery()
            .label("total_encounters"),
            select(func.count(DischargeSummary.id))
            .where(
                DischargeSummary.status == "approved",
                DischargeSummary.tenant_id == tenant_id,
            )
            .scalar_subquery()
            .label("reports_generated"),
            select(func.count(DischargeSummary.id))
            .where(
                DischargeSummary.status == "draft",
                DischargeSummary.tenant_id == tenant_id,
            )
            .scalar_subquery()
            .label("saved_drafts"),
            select(func.count(DischargeSummary.id))
            .where(
                DischargeSummary.status == "approved",
                DischargeSummary.created_at >= month_start,
                DischargeSummary.tenant_id == tenant_id,
            )
            .scalar_subquery()
            .label("reports_this_month"),
        )
    ).one()

    return DashboardStats(
        total_patients=stats.total_patients or 0,
        total_encounters=stats.total_encounters or 0,
        reports_generated=stats.reports_generated or 0,
        saved_drafts=stats.saved_drafts or 0,
        reports_this_month=stats.reports_this_month or 0,
    )


def _trend_rows(
    db: Session,
    model,
    start_date: datetime,
    tenant_id: str | None,
) -> list[TrendPoint]:
    rows = db.execute(
        select(
            func.date(model.created_at).label("day"),
            func.count(model.id).label("count"),
        )
        .where(model.created_at >= start_date)
        .where(model.tenant_id == tenant_id)
        .group_by(func.date(model.created_at))
        .order_by(func.date(model.created_at))
    ).all()
    return [TrendPoint(day=row.day, count=row.count) for row in rows]


@router.get("/patient-registration-trend", response_model=list[TrendPoint])
def patient_registration_trend(
    days: int = Query(30, ge=1, le=365),
    identity: AuthenticatedUser = Depends(get_authenticated_user),
    db: Session = Depends(get_tenant_db),
) -> list[TrendPoint]:
    start_date = datetime.now(timezone.utc) - timedelta(days=days)
    tenant_id = db.info.get("tenant_id") or get_tenant_id_from_db(db, identity.user.id)
    return _trend_rows(db, Patient, start_date, tenant_id)


@router.get("/report-generation-trend", response_model=list[TrendPoint])
def report_generation_trend(
    days: int = Query(30, ge=1, le=365),
    identity: AuthenticatedUser = Depends(get_authenticated_user),
    db: Session = Depends(get_tenant_db),
) -> list[TrendPoint]:
    start_date = datetime.now(timezone.utc) - timedelta(days=days)
    tenant_id = db.info.get("tenant_id") or get_tenant_id_from_db(db, identity.user.id)
    return _trend_rows(db, DischargeSummary, start_date, tenant_id)


@router.get("/recent-patients", response_model=list[RecentPatient])
def recent_patients(
    identity: AuthenticatedUser = Depends(get_authenticated_user),
    db: Session = Depends(get_tenant_db),
) -> list[RecentPatient]:
    tenant_id = db.info.get("tenant_id") or get_tenant_id_from_db(db, identity.user.id)
    rows = db.execute(
        select(
            Patient.id,
            Patient.patient_code,
            Patient.name,
            Patient.updated_at,
        )
        .where(Patient.tenant_id == tenant_id)
        .order_by(Patient.updated_at.desc())
        .limit(5)
    ).all()
    return [
        RecentPatient(
            id=str(row.id),
            patient_code=row.patient_code,
            name=row.name,
            updated_at=row.updated_at,
        )
        for row in rows
    ]


@router.get("/recent-encounters", response_model=list[RecentEncounter])
def recent_encounters(
    identity: AuthenticatedUser = Depends(get_authenticated_user),
    db: Session = Depends(get_tenant_db),
) -> list[RecentEncounter]:
    tenant_id = db.info.get("tenant_id") or get_tenant_id_from_db(db, identity.user.id)
    rows = db.execute(
        select(
            Encounter.id,
            Encounter.encounter_number,
            Encounter.patient_id,
            Patient.patient_code,
            Patient.name,
            Encounter.admission_date,
            DischargeSummary.status.label("summary_status"),
            Encounter.status.label("encounter_status"),
            Encounter.updated_at,
        )
        .join(Patient, (Patient.id == Encounter.patient_id) & (Patient.tenant_id == tenant_id))
        .outerjoin(
            DischargeSummary,
            (DischargeSummary.encounter_id == Encounter.id)
            & (DischargeSummary.tenant_id == tenant_id),
        )
        .where(Encounter.tenant_id == tenant_id)
        .order_by(Encounter.updated_at.desc())
        .limit(10)
    ).all()
    return [
        RecentEncounter(
            id=str(row.id),
            encounter_number=row.encounter_number,
            patient_id=str(row.patient_id),
            patient_code=row.patient_code,
            patient_name=row.name,
            admission_date=row.admission_date,
            summary_status=row.summary_status,
            encounter_status=row.encounter_status,
            updated_at=row.updated_at,
        )
        for row in rows
    ]
