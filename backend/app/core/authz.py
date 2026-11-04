from dataclasses import dataclass
from datetime import datetime, timezone
from uuid import UUID

from fastapi import Depends, HTTPException, Request, status
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import settings
from app.db.dependencies import get_db
from app.models import AuthSession, PlatformAdmin, Tenant, TenantMembership, User
from app.services.audit import record_event


@dataclass(frozen=True)
class AuthenticatedUser:
    user: User
    session: AuthSession
    is_platform_admin: bool


def token_digest(token: str) -> str:
    import hashlib

    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def get_authenticated_user(
    request: Request,
    db: Session = Depends(get_db),
) -> AuthenticatedUser:
    token = request.cookies.get(settings.AUTH_COOKIE_NAME)
    if not token:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Authentication required")
    session = db.scalar(
        select(AuthSession).where(
            AuthSession.token_hash == token_digest(token),
            AuthSession.revoked_at.is_(None),
            AuthSession.expires_at > datetime.now(timezone.utc),
        )
    )
    if session is None or session.user.status != "active":
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Authentication required")
    platform_admin = db.get(PlatformAdmin, session.user_id)
    is_platform_admin = (
        platform_admin is not None
        and platform_admin.revoked_at is None
        and session.user.email is not None
        and session.user.email.strip().lower() == settings.PLATFORM_ADMIN_EMAIL.strip().lower()
    )
    return AuthenticatedUser(session.user, session, is_platform_admin)


def require_tenant_membership(
    db: Session,
    identity: AuthenticatedUser,
    tenant_id: UUID,
    allowed_roles: set[str] | None = None,
) -> TenantMembership:
    statement = (
        select(TenantMembership)
        .join(Tenant, Tenant.id == TenantMembership.tenant_id)
        .where(
            TenantMembership.tenant_id == tenant_id,
            TenantMembership.user_id == identity.user.id,
            TenantMembership.status == "active",
            Tenant.status == "active",
        )
    )
    membership = db.scalar(statement)
    if membership is None:
        tenant_exists = db.get(Tenant, tenant_id) is not None
        if tenant_exists:
            record_event(
                db,
                action="authorization.tenant_access",
                resource_type="tenant",
                outcome="denied",
                actor_user_id=identity.user.id,
                actor_type="platform_admin" if identity.is_platform_admin else "user",
                tenant_id=tenant_id,
                resource_id=tenant_id,
                reason_code="membership_missing_or_inactive",
            )
            db.commit()
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Tenant not found")
    if allowed_roles is not None and membership.role not in allowed_roles:
        record_event(
            db,
            action="authorization.tenant_role",
            resource_type="tenant_membership",
            outcome="denied",
            actor_user_id=identity.user.id,
            actor_type="user",
            tenant_id=tenant_id,
            resource_id=membership.id,
            reason_code="role_not_allowed",
        )
        db.commit()
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Insufficient tenant role")
    return membership


def require_trusted_origin(request: Request) -> None:
    origin = request.headers.get("origin")
    if origin not in settings.frontend_origins:
        if settings.APP_ENV.lower() in {"development", "test"}:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail={"code": "ORIGIN_NOT_ALLOWED", "message": "Request origin not allowed"},
            )
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Request origin not allowed")
