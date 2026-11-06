from __future__ import annotations

from datetime import datetime, timedelta, timezone
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.authz import AuthenticatedUser, get_authenticated_user
from app.db.dependencies import get_db
from app.models import DischargeSummary, Patient, Tenant, TenantMembership
from app.schemas.dashboard import DashboardStats, RecentPatient, TrendPoint

router = APIRouter(prefix="/v1/dashboard", tags=["dashboard"])


def _tenant_id(db: Session, identity: AuthenticatedUser) -> UUID:
    membership = db.scalar(
        select(TenantMembership)
        .join(Tenant, Tenant.id == TenantMembership.tenant_id)
        .where(
            TenantMembership.user_id == identity.user.id,
            TenantMembership.status == "active",
        )
        .where(Tenant.status == "active")
        .order_by(TenantMembership.created_at.asc())
    )
    if membership is None:
        raise HTTPException(status_code=403, detail="No active hospital workspace")
    return membership.tenant_id


@router.get("/stats", response_model=DashboardStats)
def dashboard_stats(
    identity: AuthenticatedUser = Depends(get_authenticated_user),
    db: Session = Depends(get_db),
) -> DashboardStats:
    tenant_id = _tenant_id(db, identity)

    total_patients = db.scalar(
        select(func.count(Patient.id)).where(Patient.tenant_id == tenant_id)
    ) or 0

    reports_generated = db.scalar(
        select(func.count(DischargeSummary.id)).where(
            DischargeSummary.tenant_id == tenant_id,
            DischargeSummary.status == "approved",
        )
    ) or 0

    saved_drafts = db.scalar(
        select(func.count(DischargeSummary.id)).where(
            DischargeSummary.tenant_id == tenant_id,
            DischargeSummary.status == "draft",
        )
    ) or 0

    now = datetime.now(timezone.utc)
    month_start = now.replace(day=1, hour=0, minute=0, second=0, microsecond=0)

    reports_this_month = db.scalar(
        select(func.count(DischargeSummary.id)).where(
            DischargeSummary.tenant_id == tenant_id,
            DischargeSummary.status == "approved",
            DischargeSummary.created_at >= month_start,
        )
    ) or 0

    return DashboardStats(
        total_patients=total_patients,
        reports_generated=reports_generated,
        saved_drafts=saved_drafts,
        reports_this_month=reports_this_month,
    )


def _trend_rows(
    db: Session,
    tenant_id: UUID,
    model,
    start_date: datetime,
) -> list[TrendPoint]:
    rows = db.execute(
        select(
            func.date(model.created_at).label("day"),
            func.count(model.id).label("count"),
        )
        .where(model.tenant_id == tenant_id, model.created_at >= start_date)
        .group_by(func.date(model.created_at))
        .order_by(func.date(model.created_at))
    ).all()
    return [TrendPoint(day=row.day, count=row.count) for row in rows]


@router.get("/patient-registration-trend", response_model=list[TrendPoint])
def patient_registration_trend(
    days: int = Query(30, ge=1, le=365),
    identity: AuthenticatedUser = Depends(get_authenticated_user),
    db: Session = Depends(get_db),
) -> list[TrendPoint]:
    tenant_id = _tenant_id(db, identity)
    start_date = datetime.now(timezone.utc) - timedelta(days=days)
    return _trend_rows(db, tenant_id, Patient, start_date)


@router.get("/report-generation-trend", response_model=list[TrendPoint])
def report_generation_trend(
    days: int = Query(30, ge=1, le=365),
    identity: AuthenticatedUser = Depends(get_authenticated_user),
    db: Session = Depends(get_db),
) -> list[TrendPoint]:
    tenant_id = _tenant_id(db, identity)
    start_date = datetime.now(timezone.utc) - timedelta(days=days)
    return _trend_rows(
        db, tenant_id, DischargeSummary, start_date
    )


@router.get("/recent-patients", response_model=list[RecentPatient])
def recent_patients(
    identity: AuthenticatedUser = Depends(get_authenticated_user),
    db: Session = Depends(get_db),
) -> list[RecentPatient]:
    tenant_id = _tenant_id(db, identity)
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
