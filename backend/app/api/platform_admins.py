from datetime import datetime, timezone
from typing import Literal
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Request, Response, status
from pydantic import BaseModel, Field
from sqlalchemy import func, select, update
from sqlalchemy.orm import Session

from app.core.authz import AuthenticatedUser, get_authenticated_user, require_trusted_origin
from app.db.dependencies import get_db
from app.models import AuthSession, ExternalIdentity, PlatformAdmin, User
from app.services.audit import record_event

router = APIRouter(prefix="/v1/platform-admins", tags=["platform administration"])


class PlatformAdminGrantRequest(BaseModel):
    provider: Literal["google", "apple"]
    provider_subject: str = Field(min_length=1, max_length=255)


@router.post("", status_code=status.HTTP_204_NO_CONTENT)
def grant_platform_admin(
    payload: PlatformAdminGrantRequest,
    request: Request,
    identity: AuthenticatedUser = Depends(get_authenticated_user),
    _origin: None = Depends(require_trusted_origin),
    db: Session = Depends(get_db),
) -> Response:
    if not identity.is_platform_admin:
        raise HTTPException(status_code=403, detail="Platform administration access required")
    external_identity = db.scalar(
        select(ExternalIdentity).where(
            ExternalIdentity.provider == payload.provider,
            ExternalIdentity.provider_subject == payload.provider_subject,
        )
    )
    if external_identity is None or external_identity.user.status != "active":
        raise HTTPException(status_code=404, detail="Active linked account not found")
    admin = db.get(PlatformAdmin, external_identity.user_id)
    if admin is None:
        db.add(PlatformAdmin(user_id=external_identity.user_id, granted_by_user_id=identity.user.id))
    elif admin.revoked_at is not None:
        admin.revoked_at = None
        admin.granted_by_user_id = identity.user.id
    else:
        raise HTTPException(status_code=409, detail="Account is already a platform admin")
    record_event(
        db, action="platform_admin.granted", resource_type="platform_admin", outcome="success",
        actor_user_id=identity.user.id, actor_type="platform_admin", resource_id=external_identity.user_id,
        request_id=request.headers.get("x-request-id"),
    )
    db.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.post("/{user_id}/revoke", status_code=status.HTTP_204_NO_CONTENT)
def revoke_platform_admin(
    user_id: UUID,
    request: Request,
    identity: AuthenticatedUser = Depends(get_authenticated_user),
    _origin: None = Depends(require_trusted_origin),
    db: Session = Depends(get_db),
) -> Response:
    if not identity.is_platform_admin:
        raise HTTPException(status_code=403, detail="Platform administration access required")
    admin = db.get(PlatformAdmin, user_id)
    if admin is None or admin.revoked_at is not None:
        raise HTTPException(status_code=404, detail="Active platform admin not found")
    active_count = db.scalar(
        select(func.count())
        .select_from(PlatformAdmin)
        .join(User, User.id == PlatformAdmin.user_id)
        .where(PlatformAdmin.revoked_at.is_(None), User.status == "active")
    )
    if active_count <= 1:
        raise HTTPException(status_code=409, detail="The last active platform admin cannot be revoked")
    now = datetime.now(timezone.utc)
    admin.revoked_at = now
    db.execute(
        update(AuthSession)
        .where(AuthSession.user_id == user_id, AuthSession.revoked_at.is_(None))
        .values(revoked_at=now)
    )
    record_event(
        db, action="platform_admin.revoked", resource_type="platform_admin", outcome="success",
        actor_user_id=identity.user.id, actor_type="platform_admin", resource_id=user_id,
        request_id=request.headers.get("x-request-id"),
    )
    db.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)
