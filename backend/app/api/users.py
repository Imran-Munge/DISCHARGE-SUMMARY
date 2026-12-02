from datetime import datetime, timezone
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Request, Response, status
from sqlalchemy import func, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.authz import AuthenticatedUser, get_authenticated_user, require_trusted_origin
from app.core.config import settings
from app.db.dependencies import get_db
from app.models import AuthSession, Patient, PlatformAdmin, Tenant, TenantMembership, UploadObject, User
from app.schemas.auth import AdminUserAssignRequest, AdminUserCreateRequest, AdminUserResponse
from app.services.audit import record_event
from app.services.otp import InvalidPhoneNumber, normalize_phone
from app.services.passwords import hash_password

router = APIRouter(prefix="/v1/admin/users", tags=["user management"])


def _require_owner(identity: AuthenticatedUser) -> None:
    if not identity.is_platform_admin:
        raise HTTPException(status_code=403, detail="Platform owner access required")


def _response(user: User, membership: TenantMembership, tenant: Tenant) -> AdminUserResponse:
    return AdminUserResponse(
        user_id=user.id,
        tenant_id=tenant.id,
        tenant_name=tenant.name,
        username=user.username or "",
        email=user.email,
        phone=user.phone or "",
        role=membership.role,
        status=user.status,
        email_verified=user.email_verified,
    )


@router.get("", response_model=list[AdminUserResponse])
def list_users(
    identity: AuthenticatedUser = Depends(get_authenticated_user),
    db: Session = Depends(get_db),
):
    _require_owner(identity)
    rows = db.execute(
        select(User, TenantMembership, Tenant)
        .join(TenantMembership, TenantMembership.user_id == User.id)
        .join(Tenant, Tenant.id == TenantMembership.tenant_id)
        .where(User.id != identity.user.id, User.username.is_not(None), User.email.is_not(None))
        .order_by(User.created_at.desc(), TenantMembership.status.asc())
    ).all()
    seen: set[UUID] = set()
    result = []
    for user, membership, tenant in rows:
        if user.id not in seen:
            seen.add(user.id)
            result.append(_response(user, membership, tenant))
    return result


@router.post("", response_model=AdminUserResponse, status_code=status.HTTP_201_CREATED)
def create_user(
    payload: AdminUserCreateRequest,
    request: Request,
    response: Response,
    _origin: None = Depends(require_trusted_origin),
    identity: AuthenticatedUser = Depends(get_authenticated_user),
    db: Session = Depends(get_db),
):
    _require_owner(identity)
    tenant = db.get(Tenant, payload.tenant_id)
    if tenant is None or tenant.status != "active":
        raise HTTPException(status_code=404, detail="Active hospital workspace not found")

    email = str(payload.email).strip().lower()
    username = payload.username.strip().lower()
    if email == settings.PLATFORM_ADMIN_EMAIL.strip().lower():
        raise HTTPException(status_code=409, detail="The platform owner email is reserved")
    try:
        phone = normalize_phone(payload.phone)
    except InvalidPhoneNumber as exc:
        raise HTTPException(
            status_code=422,
            detail={"field": "phone", "message": "Enter a valid mobile number, including the country code (for example, +91 98765 43210)."},
        ) from exc

    duplicates = (
        ("username", db.scalar(select(User.id).where(func.lower(User.username) == username)), "This username is already in use."),
        ("email", db.scalar(select(User.id).where(func.lower(User.email) == email)), "An account with this email already exists."),
        ("phone", db.scalar(select(User.id).where(User.phone == phone)), "This mobile number is already registered."),
    )
    for field, existing, message in duplicates:
        if existing:
            raise HTTPException(status_code=409, detail={"field": field, "message": message})

    user = User(
        email=email,
        username=username,
        phone=phone,
        password_hash=hash_password(payload.password),
        status="active",
        email_verified=True,
    )
    membership = TenantMembership(
        tenant_id=tenant.id,
        user=user,
        role=payload.role,
        status="active",
    )
    db.add_all([user, membership])
    try:
        db.flush()
        record_event(
            db,
            action="admin.user.created",
            resource_type="user",
            outcome="success",
            actor_user_id=identity.user.id,
            actor_type="platform_admin",
            tenant_id=tenant.id,
            resource_id=user.id,
            request_id=request.headers.get("x-request-id"),
        )
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        checks = (
            ("username", select(User.id).where(func.lower(User.username) == username), "This username is already in use."),
            ("email", select(User.id).where(func.lower(User.email) == email), "An account with this email already exists."),
            ("phone", select(User.id).where(User.phone == phone), "This mobile number is already registered."),
        )
        for field, statement, message in checks:
            if db.scalar(statement):
                raise HTTPException(status_code=409, detail={"field": field, "message": message}) from exc
        raise HTTPException(status_code=409, detail="Account conflicts with an existing record.") from exc

    response.headers["Cache-Control"] = "no-store"
    response.headers["Pragma"] = "no-cache"
    return _response(user, membership, tenant)


@router.post("/{user_id}/assign", response_model=AdminUserResponse)
def assign_user(
    user_id: UUID,
    payload: AdminUserAssignRequest,
    request: Request,
    _origin: None = Depends(require_trusted_origin),
    identity: AuthenticatedUser = Depends(get_authenticated_user),
    db: Session = Depends(get_db),
):
    _require_owner(identity)
    user = db.get(User, user_id)
    tenant = db.get(Tenant, payload.tenant_id)
    if user is None or user.id == identity.user.id or db.get(PlatformAdmin, user_id) is not None:
        raise HTTPException(status_code=404, detail="User not found")
    if tenant is None or tenant.status != "active":
        raise HTTPException(status_code=404, detail="Active hospital workspace not found")
    if user.status == "disabled" or not user.username or not user.email or not user.password_hash:
        raise HTTPException(status_code=409, detail="This account must have an active password before it can be assigned")

    memberships = db.scalars(
        select(TenantMembership)
        .where(TenantMembership.user_id == user.id)
        .with_for_update()
    ).all()
    old_memberships = [item for item in memberships if item.tenant_id != tenant.id]
    if old_memberships:
        if len(memberships) != 1:
            raise HTTPException(status_code=409, detail="This user belongs to multiple workspaces. Review the account before moving it.")
        old_tenant_id = old_memberships[0].tenant_id
        other_members = db.scalar(
            select(func.count()).select_from(TenantMembership).where(
                TenantMembership.tenant_id == old_tenant_id,
                TenantMembership.user_id != user.id,
            )
        )
        if other_members:
            raise HTTPException(status_code=409, detail="The old workspace contains other members. Its records cannot be moved automatically.")
        has_patients = db.scalar(
            select(Patient.id).where(Patient.tenant_id == old_tenant_id).limit(1)
        ) is not None
        has_uploads = db.scalar(
            select(UploadObject.id).where(UploadObject.tenant_id == old_tenant_id).limit(1)
        ) is not None
        if has_patients or has_uploads:
            raise HTTPException(
                status_code=409,
                detail="This account belongs to a workspace with clinical records and cannot be reassigned automatically.",
            )
        old_memberships[0].status = "suspended"

    membership = next((item for item in memberships if item.tenant_id == tenant.id), None)
    if membership is None:
        membership = TenantMembership(
            tenant_id=tenant.id,
            user_id=user.id,
            role=payload.role,
            status="active",
        )
        db.add(membership)
    else:
        membership.role = payload.role
        membership.status = "active"

    now = datetime.now(timezone.utc)
    db.execute(
        update(AuthSession)
        .where(AuthSession.user_id == user.id, AuthSession.revoked_at.is_(None))
        .values(revoked_at=now)
    )
    user.status = "active"
    user.email_verified = True
    user.email_verification_hash = None
    user.email_verification_expires_at = None
    user.email_verification_attempts = 0
    record_event(
        db,
        action="admin.user.assigned",
        resource_type="user",
        outcome="success",
        actor_user_id=identity.user.id,
        actor_type="platform_admin",
        tenant_id=tenant.id,
        resource_id=user.id,
        request_id=request.headers.get("x-request-id"),
    )
    db.commit()
    response = _response(user, membership, tenant)
    return response


@router.post("/{user_id}/disable", status_code=204)
def disable_user(
    user_id: UUID,
    request: Request,
    _origin: None = Depends(require_trusted_origin),
    identity: AuthenticatedUser = Depends(get_authenticated_user),
    db: Session = Depends(get_db),
):
    _require_owner(identity)
    user = db.get(User, user_id)
    if user is None or user.id == identity.user.id or db.get(PlatformAdmin, user_id) is not None:
        raise HTTPException(status_code=404, detail="User not found")

    now = datetime.now(timezone.utc)
    user.status = "disabled"
    db.execute(
        update(TenantMembership)
        .where(TenantMembership.user_id == user.id)
        .values(status="suspended")
    )
    db.execute(
        update(AuthSession)
        .where(AuthSession.user_id == user.id, AuthSession.revoked_at.is_(None))
        .values(revoked_at=now)
    )
    record_event(
        db,
        action="admin.user.disabled",
        resource_type="user",
        outcome="success",
        actor_user_id=identity.user.id,
        actor_type="platform_admin",
        resource_id=user.id,
        request_id=request.headers.get("x-request-id"),
    )
    db.commit()
    return Response(status_code=204)
