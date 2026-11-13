from dataclasses import dataclass
from collections.abc import Generator
from datetime import datetime, timezone
from uuid import UUID

from fastapi import Depends, HTTPException, Request, status
from sqlalchemy import select, text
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


def _reset_tenant_context(db: Session) -> None:
    """Reset PostgreSQL tenant context without masking the original error.

    A failed request leaves PostgreSQL in an aborted transaction; roll it back
    so the context reset can run, and never let cleanup raise and mask the
    original database exception.
    """
    try:
        db.rollback()
    except Exception:
        pass
    try:
        db.execute(text("SELECT set_config('myapp.tenant_id', NULL, true)"))
        db.execute(text("SELECT set_config('myapp.user_id', NULL, true)"))
    except Exception:
        pass


def get_authenticated_user(
    request: Request,
    db: Session = Depends(get_db),
) -> AuthenticatedUser:
    token = request.cookies.get(settings.AUTH_COOKIE_NAME)
    if not token:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Authentication required")
    auth_row = db.execute(
        select(AuthSession, User, PlatformAdmin)
        .join(User, User.id == AuthSession.user_id)
        .outerjoin(PlatformAdmin, PlatformAdmin.user_id == AuthSession.user_id)
        .where(
            AuthSession.token_hash == token_digest(token),
            AuthSession.revoked_at.is_(None),
            AuthSession.expires_at > datetime.now(timezone.utc),
        )
    ).first()
    if auth_row is None:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Authentication required")
    session, user, platform_admin = auth_row
    if user.status != "active":
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Authentication required")
    is_platform_admin = (
        platform_admin is not None
        and platform_admin.revoked_at is None
        and user.email is not None
        and user.email.strip().lower() == settings.PLATFORM_ADMIN_EMAIL.strip().lower()
    )
    return AuthenticatedUser(user, session, is_platform_admin)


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


# ---------------------------------------------------------------------------
# Tenant context dependencies
# ---------------------------------------------------------------------------

def get_user_active_memberships(
    db: Session,
    user_id: UUID,
) -> list[TenantMembership]:
    """Return the user's active tenant memberships, ordered by creation date."""
    return list(
        db.scalars(
            select(TenantMembership)
            .join(Tenant, Tenant.id == TenantMembership.tenant_id)
            .where(
                TenantMembership.user_id == user_id,
                TenantMembership.status == "active",
                Tenant.status == "active",
            )
            .order_by(TenantMembership.created_at.asc())
        ).all()
    )


def resolve_tenant_id(
    memberships: list[TenantMembership],
) -> UUID:
    """Resolve the active tenant from the user's memberships.

    If the user has exactly one active membership, return it.
    If multiple, raise an error asking the user to specify which tenant
    via an explicit tenant-scoped route (e.g. /v1/tenants/{tenant_id}/...).
    If none, raise an error.
    """
    if not memberships:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="No active tenant workspace",
        )
    if len(memberships) > 1:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="User belongs to multiple tenants. Please specify which tenant to access.",
        )
    return memberships[0].tenant_id


def get_tenant_db(
    identity: AuthenticatedUser = Depends(get_authenticated_user),
    db: Session = Depends(get_db),
) -> Generator[Session, None, None]:
    """Yield a database session with tenant context established via SET LOCAL.

    The tenant is derived from the authenticated user's active memberships.
    Users with exactly one active membership are resolved automatically.
    Users with multiple memberships must specify which tenant via an explicit
    tenant-scoped route (e.g. /v1/tenants/{tenant_id}/...).

    Uses set_config(..., true) so the setting is transaction-local and is
    automatically reverted when the transaction ends. An explicit reset is
    also issued in the finally block as defense-in-depth against connection
    pool reuse.
    """
    is_postgresql = (
        getattr(getattr(db, 'bind', None), 'dialect', None) is not None
        and getattr(db.bind.dialect, 'name', None) == 'postgresql'
    )
    if is_postgresql:
        # Set user context FIRST so tenant_memberships RLS policy can match
        # when we query the user's memberships below.
        db.execute(
            text("SELECT set_config('myapp.user_id', :uid, true)"),
            {"uid": str(identity.user.id)},
        )
    memberships = get_user_active_memberships(db, identity.user.id)
    tenant_id = resolve_tenant_id(memberships)
    if is_postgresql:
        db.execute(
            text("SELECT set_config('myapp.tenant_id', :tid, true)"),
            {"tid": str(tenant_id)},
        )
    # Store tenant_id in session info for application-level tenant filtering
    # on databases that do not support RLS (e.g. SQLite in tests).
    db.info["tenant_id"] = tenant_id
    try:
        yield db
    finally:
        if is_postgresql:
            _reset_tenant_context(db)
        db.info.pop("tenant_id", None)


def get_tenant_id_from_db(
    db: Session,
    user_id: UUID,
) -> UUID | None:
    """Get the tenant_id for the current database session.

    First checks db.info["tenant_id"] (set by get_tenant_db dependency),
    then falls back to querying the user's active memberships. This allows
    route functions called directly (e.g. in tests) to still resolve the
    tenant context.

    Returns the tenant_id if found, None otherwise.
    """
    tenant_id = db.info.get("tenant_id")
    if tenant_id is not None:
        return tenant_id
    memberships = get_user_active_memberships(db, user_id)
    return resolve_tenant_id(memberships)


def get_tenant_db_for_path(
    request: Request,
    identity: AuthenticatedUser = Depends(get_authenticated_user),
    db: Session = Depends(get_db),
) -> Generator[Session, None, None]:
    """Yield a database session with tenant context from the URL path parameter.

    Extracts tenant_id from request.path_params (set by FastAPI route matching),
    verifies the user has active membership in that tenant, then sets the
    PostgreSQL session-local context.

    Used by routes with tenant_id in the URL path (e.g. /v1/tenants/{tenant_id}/...).
    """
    tenant_id_str = request.path_params.get("tenant_id")
    if not tenant_id_str:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Missing tenant_id")
    try:
        tenant_id = UUID(tenant_id_str)
    except (ValueError, AttributeError):
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Invalid tenant_id")

    is_postgresql = (
        getattr(getattr(db, 'bind', None), 'dialect', None) is not None
        and getattr(db.bind.dialect, 'name', None) == 'postgresql'
    )
    if is_postgresql:
        # Set user context FIRST so tenant_memberships RLS policy can match
        # when require_tenant_membership queries the table below.
        db.execute(
            text("SELECT set_config('myapp.user_id', :uid, true)"),
            {"uid": str(identity.user.id)},
        )
    require_tenant_membership(db, identity, tenant_id)
    if is_postgresql:
        db.execute(
            text("SELECT set_config('myapp.tenant_id', :tid, true)"),
            {"tid": str(tenant_id)},
        )
    # Store tenant_id in session info for application-level tenant filtering
    # on databases that do not support RLS (e.g. SQLite in tests).
    db.info["tenant_id"] = tenant_id
    try:
        yield db
    finally:
        if is_postgresql:
            _reset_tenant_context(db)
        db.info.pop("tenant_id", None)


def get_tenant_id_from_db(
    db: Session,
    user_id: UUID,
) -> UUID | None:
    """Get the tenant_id for the current database session.

    First checks db.info["tenant_id"] (set by get_tenant_db dependency),
    then falls back to querying the user's active memberships. This allows
    route functions called directly (e.g. in tests) to still resolve the
    tenant context.

    Returns the tenant_id if found, None otherwise.
    """
    tenant_id = db.info.get("tenant_id")
    if tenant_id is not None:
        return tenant_id
    memberships = get_user_active_memberships(db, user_id)
    return resolve_tenant_id(memberships)
