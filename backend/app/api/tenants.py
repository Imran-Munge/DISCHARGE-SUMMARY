from datetime import datetime, timedelta, timezone
import secrets
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response, status
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.authz import AuthenticatedUser, get_authenticated_user, require_tenant_membership, require_trusted_origin
from app.db.dependencies import get_db
from app.models import AuditEvent, HospitalProfile, PlatformAdmin, Tenant, TenantInvitation
from app.schemas.auth import (
    AuditEventPage,
    AuditEventResponse,
    InvitationCreateRequest,
    InvitationCreateResponse,
    TenantCreateRequest,
    TenantCreateResponse,
    TenantResponse,
)
from app.services.audit import record_event
from app.services.otp import InvalidPhoneNumber, normalize_phone
from app.core.authz import token_digest

router = APIRouter(prefix="/v1", tags=["tenants"])
INVITATION_TTL = timedelta(days=7)


@router.post("/tenants", response_model=TenantCreateResponse, status_code=status.HTTP_201_CREATED)
def create_tenant(
    payload: TenantCreateRequest,
    request: Request,
    response: Response,
    _origin: None = Depends(require_trusted_origin),
    identity: AuthenticatedUser = Depends(get_authenticated_user),
    db: Session = Depends(get_db),
) -> TenantCreateResponse:
    if not identity.is_platform_admin or db.get(PlatformAdmin, identity.user.id) is None:
        raise HTTPException(status_code=403, detail="Platform onboarding access required")

    now = datetime.now(timezone.utc)
    tenant = Tenant(name=payload.name.strip(), status="active", timezone=payload.timezone)
    tenant.hospital_profile = HospitalProfile()
    db.add(tenant)
    db.flush()
    invitation_code = secrets.token_urlsafe(32)
    invitation = TenantInvitation(
        tenant_id=tenant.id,
        email=str(payload.initial_admin_email).strip().lower(),
        role="hospital_admin",
        token_hash=token_digest(invitation_code),
        invited_by_user_id=identity.user.id,
        expires_at=now + INVITATION_TTL,
    )
    db.add(invitation)
    db.flush()
    record_event(
        db, action="tenant.created", resource_type="tenant", outcome="success",
        actor_user_id=identity.user.id, actor_type="platform_admin", tenant_id=tenant.id,
        resource_id=tenant.id, request_id=request.headers.get("x-request-id"),
    )
    record_event(
        db, action="membership.invitation.created", resource_type="tenant_invitation", outcome="success",
        actor_user_id=identity.user.id, actor_type="platform_admin", tenant_id=tenant.id,
        resource_id=invitation.id, request_id=request.headers.get("x-request-id"),
    )
    db.commit()
    response.headers["Cache-Control"] = "no-store"
    return TenantCreateResponse(tenant_id=tenant.id, invitation_code=invitation_code, invitation_expires_at=invitation.expires_at)


@router.get("/tenants/{tenant_id}", response_model=TenantResponse)
def get_tenant(
    tenant_id: UUID,
    identity: AuthenticatedUser = Depends(get_authenticated_user),
    db: Session = Depends(get_db),
) -> TenantResponse:
    require_tenant_membership(db, identity, tenant_id)
    tenant = db.get(Tenant, tenant_id)
    return TenantResponse(id=tenant.id, name=tenant.name, status=tenant.status, timezone=tenant.timezone)


@router.post(
    "/tenants/{tenant_id}/invitations",
    response_model=InvitationCreateResponse,
    status_code=status.HTTP_201_CREATED,
)
def create_invitation(
    tenant_id: UUID,
    payload: InvitationCreateRequest,
    request: Request,
    response: Response,
    _origin: None = Depends(require_trusted_origin),
    identity: AuthenticatedUser = Depends(get_authenticated_user),
    db: Session = Depends(get_db),
) -> InvitationCreateResponse:
    require_tenant_membership(db, identity, tenant_id, {"hospital_admin"})
    code = secrets.token_urlsafe(32)
    now = datetime.now(timezone.utc)
    phone = None
    if payload.phone:
        try:
            phone = normalize_phone(payload.phone)
        except InvalidPhoneNumber as exc:
            raise HTTPException(status_code=422, detail="Invalid phone number") from exc
    invitation = TenantInvitation(
        tenant_id=tenant_id,
        email=str(payload.email).strip().lower(),
        phone=phone,
        role=payload.role,
        token_hash=token_digest(code),
        invited_by_user_id=identity.user.id,
        expires_at=now + INVITATION_TTL,
    )
    db.add(invitation)
    db.flush()
    record_event(
        db, action="membership.invitation.created", resource_type="tenant_invitation", outcome="success",
        actor_user_id=identity.user.id, actor_type="user", tenant_id=tenant_id,
        resource_id=invitation.id, request_id=request.headers.get("x-request-id"),
    )
    db.commit()
    response.headers["Cache-Control"] = "no-store"
    return InvitationCreateResponse(invitation_id=invitation.id, invitation_code=code, expires_at=invitation.expires_at)


@router.get("/tenants/{tenant_id}/audit-events", response_model=AuditEventPage)
def get_audit_events(
    tenant_id: UUID,
    limit: int = Query(default=50, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
    identity: AuthenticatedUser = Depends(get_authenticated_user),
    db: Session = Depends(get_db),
) -> AuditEventPage:
    require_tenant_membership(db, identity, tenant_id, {"hospital_admin"})
    rows = db.scalars(
        select(AuditEvent)
        .where(AuditEvent.tenant_id == tenant_id)
        .order_by(AuditEvent.created_at.desc(), AuditEvent.id.desc())
        .offset(offset)
        .limit(limit + 1)
    ).all()
    has_more = len(rows) > limit
    items = rows[:limit]
    return AuditEventPage(
        items=[
            AuditEventResponse(
                id=event.id,
                actor_user_id=event.actor_user_id,
                actor_type=event.actor_type,
                action=event.action,
                resource_type=event.resource_type,
                resource_id=event.resource_id,
                outcome=event.outcome,
                reason_code=event.reason_code,
                request_id=event.request_id,
                created_at=event.created_at,
            )
            for event in items
        ],
        limit=limit,
        offset=offset,
        has_more=has_more,
    )
