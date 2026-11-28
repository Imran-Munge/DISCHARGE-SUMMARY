from datetime import datetime, timedelta, timezone
import secrets
import logging
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response, status
from sqlalchemy import func, select, update
from sqlalchemy.exc import IntegrityError, SQLAlchemyError
from sqlalchemy.orm import Session
from pydantic import BaseModel, Field

from app.core.authz import AuthenticatedUser, get_authenticated_user, get_tenant_db_for_path, require_trusted_origin
from app.db.dependencies import get_db
from app.models import AuditEvent, AuthSession, HospitalProfile, PlatformAdmin, Tenant, TenantInvitation, TenantMembership, User
from app.schemas.auth import (
    AuditEventPage,
    AuditEventResponse,
    InvitationCreateRequest,
    InvitationCreateResponse,
    TenantCreateRequest,
    TenantCreateResponse,
    TenantResponse,
    TenantStatusUpdateRequest,
)
from app.services.audit import record_event
from app.services.otp import InvalidPhoneNumber, normalize_phone, generate_otp, otp_hash
from app.core.authz import token_digest
from app.core.config import settings
from app.services.passwords import hash_password

router = APIRouter(prefix="/v1", tags=["tenants"])
logger = logging.getLogger("tenants.invitations")
INVITATION_TTL = timedelta(days=7)


class TeamMemberResponse(BaseModel):
    user_id: UUID
    email: str | None
    role: str
    status: str


class WorkspaceAdminAccountResponse(BaseModel):
    user_id: UUID
    username: str
    email: str | None


class WorkspaceAdminPasswordUpdate(BaseModel):
    password: str = Field(min_length=10, max_length=72)


def _send_invitation_email(email: str, tenant_name: str, pin: str, expires_at: datetime) -> bool:
    """Deliver the short-lived invitation PIN through the configured transactional email provider."""
    if settings.EMAIL_PROVIDER == "test":
        return False
    if not settings.EMAIL_FROM:
        logger.error("Invitation email not sent: EMAIL_FROM is not configured")
        return False
    subject = f"Your invitation to {tenant_name}"
    text_body = (
        f"You are invited to join {tenant_name} on Discharge Summary.\n\n"
        f"Your one-time setup PIN is: {pin}\n\n"
        f"Enter this PIN with {email} on the sign-in page to create your password. "
        f"The PIN expires at {expires_at.isoformat()} and can be used once."
    )
    html_body = (
        f"<p>You are invited to join <strong>{tenant_name}</strong> on Discharge Summary.</p>"
        f"<p>Your one-time setup PIN is:</p><p style='font-size:28px;font-weight:700;letter-spacing:8px'>{pin}</p>"
        f"<p>Use the invited email address <strong>{email}</strong>. The PIN expires at {expires_at.isoformat()} and can be used once.</p>"
    )
    try:
        if settings.EMAIL_PROVIDER == "resend":
            import httpx
            if not settings.RESEND_API_KEY:
                logger.error("Invitation email not sent: RESEND_API_KEY is not configured")
                return False
            response = httpx.post(
                "https://api.resend.com/emails",
                headers={"Authorization": f"Bearer {settings.RESEND_API_KEY}", "Content-Type": "application/json"},
                json={"from": settings.EMAIL_FROM, "to": [email], "subject": subject, "text": text_body, "html": html_body},
                timeout=15,
            )
            response.raise_for_status()
            return True
        if settings.EMAIL_PROVIDER == "ses":
            import boto3
            boto3.client("ses", region_name=settings.SMS_REGION).send_email(
                Source=settings.EMAIL_FROM,
                Destination={"ToAddresses": [email]},
                Message={"Subject": {"Data": subject}, "Body": {"Text": {"Data": text_body}, "Html": {"Data": html_body}}},
            )
            return True
        return False
    except Exception:
        logger.exception("Invitation PIN email delivery failed")
        return False


@router.get("/tenants", response_model=list[TenantResponse])
def list_tenants(
    identity: AuthenticatedUser = Depends(get_authenticated_user),
    db: Session = Depends(get_db),
) -> list[TenantResponse]:
    if not identity.is_platform_admin:
        raise HTTPException(status_code=403, detail="Platform administration access required")
    tenants = db.scalars(select(Tenant).order_by(Tenant.name.asc())).all()
    return [
        TenantResponse(id=tenant.id, name=tenant.name, status=tenant.status, timezone=tenant.timezone)
        for tenant in tenants
    ]


@router.get("/tenants/{tenant_id}/admin-accounts", response_model=list[WorkspaceAdminAccountResponse])
def list_workspace_admin_accounts(
    tenant_id: UUID,
    identity: AuthenticatedUser = Depends(get_authenticated_user),
    db: Session = Depends(get_db),
) -> list[WorkspaceAdminAccountResponse]:
    if not identity.is_platform_admin or db.get(PlatformAdmin, identity.user.id) is None:
        raise HTTPException(status_code=403, detail="Platform administration access required")
    rows = db.execute(
        select(User.id, User.username, User.email)
        .join(TenantMembership, TenantMembership.user_id == User.id)
        .where(
            TenantMembership.tenant_id == tenant_id,
            TenantMembership.role == "hospital_admin",
            TenantMembership.status == "active",
            User.status == "active",
        )
        .order_by(User.username.asc())
    ).all()
    return [WorkspaceAdminAccountResponse(user_id=row.id, username=row.username or "", email=row.email) for row in rows]


@router.put("/tenants/{tenant_id}/admin-accounts/{user_id}/password", status_code=status.HTTP_204_NO_CONTENT)
def update_workspace_admin_password(
    tenant_id: UUID,
    user_id: UUID,
    payload: WorkspaceAdminPasswordUpdate,
    request: Request,
    _origin: None = Depends(require_trusted_origin),
    identity: AuthenticatedUser = Depends(get_authenticated_user),
    db: Session = Depends(get_db),
) -> Response:
    if not identity.is_platform_admin or db.get(PlatformAdmin, identity.user.id) is None:
        raise HTTPException(status_code=403, detail="Platform administration access required")
    membership = db.scalar(
        select(TenantMembership)
        .where(
            TenantMembership.tenant_id == tenant_id,
            TenantMembership.user_id == user_id,
            TenantMembership.role == "hospital_admin",
            TenantMembership.status == "active",
        )
        .with_for_update()
    )
    user = db.scalar(select(User).where(User.id == user_id).with_for_update())
    if membership is None or user is None or user.status != "active" or db.get(PlatformAdmin, user_id) is not None:
        raise HTTPException(status_code=404, detail="Active workspace administrator not found")

    user.password_hash = hash_password(payload.password)
    now = datetime.now(timezone.utc)
    db.execute(
        update(AuthSession)
        .where(AuthSession.user_id == user.id, AuthSession.revoked_at.is_(None))
        .values(revoked_at=now)
    )
    record_event(
        db, action="tenant.admin_password.changed", resource_type="user", outcome="success",
        actor_user_id=identity.user.id, actor_type="platform_admin", tenant_id=tenant_id,
        resource_id=user.id, request_id=request.headers.get("x-request-id"),
    )
    db.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.post("/tenants", response_model=TenantCreateResponse, status_code=status.HTTP_201_CREATED)
def create_tenant(
    payload: TenantCreateRequest,
    request: Request,
    _origin: None = Depends(require_trusted_origin),
    identity: AuthenticatedUser = Depends(get_authenticated_user),
    db: Session = Depends(get_db),
) -> TenantCreateResponse:
    if not identity.is_platform_admin or db.get(PlatformAdmin, identity.user.id) is None:
        raise HTTPException(status_code=403, detail="Platform administration access required")

    username = payload.username.strip().lower()
    if db.scalar(select(User.id).where(func.lower(User.username) == username)):
        raise HTTPException(status_code=409, detail="This username is already in use.")

    tenant = Tenant(name=payload.name.strip(), status="active", timezone=payload.timezone)
    tenant.hospital_profile = HospitalProfile()
    hospital_user = User(
        username=username,
        password_hash=hash_password(payload.password),
        status="active",
        email_verified=True,
    )
    membership = TenantMembership(
        tenant=tenant,
        user=hospital_user,
        role="hospital_admin",
        status="active",
    )
    db.add_all([tenant, hospital_user, membership])
    try:
        db.flush()
        record_event(
            db,
            action="tenant.created",
            resource_type="tenant",
            outcome="success",
            actor_user_id=identity.user.id,
            actor_type="platform_admin",
            tenant_id=tenant.id,
            resource_id=tenant.id,
            request_id=request.headers.get("x-request-id"),
        )
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        raise HTTPException(status_code=409, detail="This hospital username is already in use.") from exc

    return TenantCreateResponse(
        tenant_id=tenant.id,
        name=tenant.name,
        username=username,
        status=tenant.status,
    )


@router.patch("/tenants/{tenant_id}/status", response_model=TenantResponse)
def update_tenant_status(
    tenant_id: UUID,
    payload: TenantStatusUpdateRequest,
    request: Request,
    _origin: None = Depends(require_trusted_origin),
    identity: AuthenticatedUser = Depends(get_authenticated_user),
    db: Session = Depends(get_db),
) -> TenantResponse:
    """Suspend or restore a hospital workspace without deleting clinical records."""
    if not identity.is_platform_admin or db.get(PlatformAdmin, identity.user.id) is None:
        raise HTTPException(status_code=403, detail="Platform administration access required")

    tenant = db.scalar(select(Tenant).where(Tenant.id == tenant_id).with_for_update())
    if tenant is None:
        raise HTTPException(status_code=404, detail="Hospital workspace not found")
    if tenant.status not in {"active", "suspended", "pending"}:
        raise HTTPException(status_code=409, detail="Hospital workspace cannot be changed from its current status")

    previous_status = tenant.status
    if previous_status != payload.status:
        tenant.status = payload.status
        record_event(
            db,
            action="tenant.suspended" if payload.status == "suspended" else "tenant.reactivated",
            resource_type="tenant",
            outcome="success",
            actor_user_id=identity.user.id,
            actor_type="platform_admin",
            tenant_id=tenant.id,
            resource_id=tenant.id,
            reason_code="admin_requested",
            previous_status=previous_status,
            new_status=payload.status,
            request_id=request.headers.get("x-request-id"),
        )
        try:
            db.commit()
            db.refresh(tenant)
        except SQLAlchemyError as exc:
            db.rollback()
            logger.error(
                "Tenant status transaction failed reason_code=DATABASE_OR_SESSION_ERROR tenant_id=%s",
                tenant_id,
            )
            raise HTTPException(status_code=503, detail="Hospital status could not be updated") from exc

    return TenantResponse(id=tenant.id, name=tenant.name, status=tenant.status, timezone=tenant.timezone)


@router.get("/tenants/{tenant_id}", response_model=TenantResponse)
def get_tenant(
    tenant_id: UUID,
    identity: AuthenticatedUser = Depends(get_authenticated_user),
    db: Session = Depends(get_tenant_db_for_path),
) -> TenantResponse:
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
    db: Session = Depends(get_tenant_db_for_path),
) -> InvitationCreateResponse:
    code = secrets.token_urlsafe(32)
    pin = generate_otp()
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
        setup_pin_hash=otp_hash(pin),
        setup_pin_expires_at=now + timedelta(seconds=settings.INVITATION_PIN_TTL_SECONDS),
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
    email_sent = _send_invitation_email(str(payload.email).strip().lower(), db.get(Tenant, tenant_id).name, pin, invitation.setup_pin_expires_at)
    response.headers["Cache-Control"] = "no-store"
    return InvitationCreateResponse(invitation_id=invitation.id, invitation_pin=pin if settings.APP_ENV.lower() in {"development", "test"} else None, email_sent=email_sent, pin_expires_at=invitation.setup_pin_expires_at, expires_at=invitation.expires_at)


@router.get("/tenants/{tenant_id}/members", response_model=list[TeamMemberResponse])
def list_tenant_members(
    tenant_id: UUID,
    identity: AuthenticatedUser = Depends(get_authenticated_user),
    db: Session = Depends(get_tenant_db_for_path),
) -> list[TeamMemberResponse]:
    rows = db.execute(
        select(TenantMembership, User.email)
        .join(User, User.id == TenantMembership.user_id)
        .where(TenantMembership.tenant_id == tenant_id)
        .order_by(TenantMembership.role.asc(), User.email.asc())
    ).all()
    return [
        TeamMemberResponse(user_id=membership.user_id, email=email, role=membership.role, status=membership.status)
        for membership, email in rows
    ]


@router.get("/tenants/{tenant_id}/audit-events", response_model=AuditEventPage)
def get_audit_events(
    tenant_id: UUID,
    limit: int = Query(default=50, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
    identity: AuthenticatedUser = Depends(get_authenticated_user),
    db: Session = Depends(get_tenant_db_for_path),
) -> AuditEventPage:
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
                previous_status=event.previous_status,
                new_status=event.new_status,
                request_id=event.request_id,
                created_at=event.created_at,
            )
            for event in items
        ],
        limit=limit,
        offset=offset,
        has_more=has_more,
    )
