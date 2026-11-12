from uuid import UUID, uuid4
import re

from sqlalchemy.orm import Session

from app.models import AuditEvent


def record_event(
    db: Session,
    *,
    action: str,
    resource_type: str,
    outcome: str,
    actor_user_id: UUID | None = None,
    actor_type: str = "anonymous",
    tenant_id: UUID | None = None,
    resource_id: UUID | None = None,
    reason_code: str | None = None,
    previous_status: str | None = None,
    new_status: str | None = None,
    request_id: str | None = None,
) -> AuditEvent:
    if request_id is not None and (len(request_id) > 64 or re.fullmatch(r"[A-Za-z0-9._:-]+", request_id) is None):
        request_id = None
    event = AuditEvent(
        id=uuid4(),
        tenant_id=tenant_id,
        actor_user_id=actor_user_id,
        actor_type=actor_type,
        action=action,
        resource_type=resource_type,
        resource_id=resource_id,
        outcome=outcome,
        reason_code=reason_code,
        previous_status=previous_status,
        new_status=new_status,
        request_id=request_id,
    )
    db.add(event)
    return event
