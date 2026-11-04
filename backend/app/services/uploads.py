from uuid import UUID

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import UploadObject
from app.services.audit import record_event


def record_malware_scan_result(
    db: Session,
    *,
    upload_id: UUID,
    is_clean: bool,
) -> UploadObject:
    """Worker-only transition after a trusted malware scanner has completed."""
    upload = db.scalar(select(UploadObject).where(UploadObject.id == upload_id).with_for_update())
    if upload is None or upload.status != "quarantined":
        raise ValueError("Only quarantined uploads can receive a scan result")
    upload.status = "clean" if is_clean else "rejected"
    record_event(
        db,
        action="upload.malware_scan",
        resource_type="upload",
        outcome="success" if is_clean else "failure",
        actor_type="system",
        tenant_id=upload.tenant_id,
        resource_id=upload.id,
        reason_code="malware_clean" if is_clean else "malware_rejected",
    )
    db.commit()
    return upload
