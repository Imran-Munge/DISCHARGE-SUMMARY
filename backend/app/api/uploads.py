from uuid import UUID, uuid4

from fastapi import APIRouter, Depends, HTTPException, Request, Response, status
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.authz import AuthenticatedUser, get_authenticated_user, require_tenant_membership, require_trusted_origin
from app.core.config import settings
from app.db.dependencies import get_db
from app.models import UploadObject
from app.schemas.auth import UploadCreateRequest, UploadCreateResponse, UploadResponse
from app.services.audit import record_event
from app.services.storage import InvalidUpload, PrivateS3Storage, StorageUnavailable

router = APIRouter(prefix="/v1/tenants/{tenant_id}/uploads", tags=["uploads"])


@router.post("", response_model=UploadCreateResponse, status_code=status.HTTP_201_CREATED)
def create_upload(
    tenant_id: UUID,
    payload: UploadCreateRequest,
    request: Request,
    response: Response,
    _origin: None = Depends(require_trusted_origin),
    identity: AuthenticatedUser = Depends(get_authenticated_user),
    db: Session = Depends(get_db),
) -> UploadCreateResponse:
    require_tenant_membership(db, identity, tenant_id)
    if payload.size_bytes > settings.UPLOAD_MAX_BYTES:
        raise HTTPException(status_code=413, detail="Upload exceeds the configured size limit")
    try:
        storage = PrivateS3Storage()
        upload_id = uuid4()
        grant = storage.create_upload_grant(
            tenant_id, upload_id, payload.content_type, payload.size_bytes, payload.checksum_sha256
        )
    except StorageUnavailable as exc:
        raise HTTPException(status_code=503, detail="Private upload storage is unavailable") from exc

    upload = UploadObject(
        id=upload_id,
        tenant_id=tenant_id,
        uploaded_by_user_id=identity.user.id,
        storage_key=grant.storage_key,
        content_type=payload.content_type,
        expected_bytes=payload.size_bytes,
        checksum_sha256=payload.checksum_sha256,
        status="pending_upload",
    )
    db.add(upload)
    record_event(
        db, action="upload.created", resource_type="upload", outcome="success",
        actor_user_id=identity.user.id, actor_type="user", tenant_id=tenant_id,
        resource_id=upload.id, request_id=request.headers.get("x-request-id"),
    )
    db.commit()
    response.headers["Cache-Control"] = "no-store"
    return UploadCreateResponse(
        upload_id=upload.id,
        upload_url=grant.url,
        upload_headers=grant.headers,
        expires_in_seconds=settings.UPLOAD_URL_TTL_SECONDS,
    )


@router.post("/{upload_id}/complete", response_model=UploadResponse)
def complete_upload(
    tenant_id: UUID,
    upload_id: UUID,
    request: Request,
    _origin: None = Depends(require_trusted_origin),
    identity: AuthenticatedUser = Depends(get_authenticated_user),
    db: Session = Depends(get_db),
) -> UploadResponse:
    require_tenant_membership(db, identity, tenant_id)
    upload = db.scalar(
        select(UploadObject).where(UploadObject.id == upload_id, UploadObject.tenant_id == tenant_id)
    )
    if upload is None:
        raise HTTPException(status_code=404, detail="Upload not found")
    if upload.status != "pending_upload":
        raise HTTPException(status_code=409, detail="Upload is not awaiting completion")
    try:
        PrivateS3Storage().verify_uploaded_object(
            upload.storage_key, upload.content_type, upload.expected_bytes, upload.checksum_sha256
        )
    except InvalidUpload as exc:
        upload.status = "rejected"
        record_event(
            db, action="upload.validation_failed", resource_type="upload", outcome="failure",
            actor_user_id=identity.user.id, actor_type="user", tenant_id=tenant_id,
            resource_id=upload.id, reason_code="invalid_upload", request_id=request.headers.get("x-request-id"),
        )
        db.commit()
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except StorageUnavailable as exc:
        raise HTTPException(status_code=503, detail="Private upload storage is unavailable") from exc

    # New files stay quarantined until an independently configured malware scanner clears them.
    upload.status = "quarantined"
    record_event(
        db, action="upload.quarantined", resource_type="upload", outcome="success",
        actor_user_id=identity.user.id, actor_type="user", tenant_id=tenant_id,
        resource_id=upload.id, request_id=request.headers.get("x-request-id"),
    )
    db.commit()
    return UploadResponse(upload_id=upload.id, status=upload.status)


@router.get("/{upload_id}", response_model=UploadResponse)
def get_upload(
    tenant_id: UUID,
    upload_id: UUID,
    identity: AuthenticatedUser = Depends(get_authenticated_user),
    db: Session = Depends(get_db),
) -> UploadResponse:
    require_tenant_membership(db, identity, tenant_id)
    upload = db.scalar(
        select(UploadObject).where(UploadObject.id == upload_id, UploadObject.tenant_id == tenant_id)
    )
    if upload is None:
        raise HTTPException(status_code=404, detail="Upload not found")
    return UploadResponse(upload_id=upload.id, status=upload.status)


@router.get("/{upload_id}/download")
def create_download_link(
    tenant_id: UUID,
    upload_id: UUID,
    request: Request,
    response: Response,
    identity: AuthenticatedUser = Depends(get_authenticated_user),
    db: Session = Depends(get_db),
) -> dict[str, str | int]:
    require_tenant_membership(db, identity, tenant_id)
    upload = db.scalar(
        select(UploadObject).where(UploadObject.id == upload_id, UploadObject.tenant_id == tenant_id)
    )
    if upload is None:
        raise HTTPException(status_code=404, detail="Upload not found")
    if upload.status != "clean":
        raise HTTPException(status_code=409, detail="Upload is not cleared for access")
    try:
        url = PrivateS3Storage().create_download_url(upload.storage_key)
    except StorageUnavailable as exc:
        raise HTTPException(status_code=503, detail="Private upload storage is unavailable") from exc
    record_event(
        db, action="upload.download_link_issued", resource_type="upload", outcome="success",
        actor_user_id=identity.user.id, actor_type="user", tenant_id=tenant_id,
        resource_id=upload.id, request_id=request.headers.get("x-request-id"),
    )
    db.commit()
    response.headers["Cache-Control"] = "no-store"
    return {"url": url, "expires_in_seconds": settings.UPLOAD_URL_TTL_SECONDS}
