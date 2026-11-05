from datetime import datetime, timedelta, timezone
import logging
import secrets
from uuid import UUID

import httpx
from fastapi import APIRouter, Depends, HTTPException, Request, Response, status
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.authz import AuthenticatedUser, get_authenticated_user, require_trusted_origin
from app.core.config import settings
from app.db.dependencies import get_db
from app.models import PlatformAdmin, Tenant, TenantMembership, User
from app.schemas.auth import AdminUserCreateRequest, AdminUserResponse, EmailVerifyRequest
from app.services.otp import InvalidPhoneNumber, generate_otp, otp_hash, normalize_phone
from app.services.passwords import hash_password

router = APIRouter(prefix="/v1/admin/users", tags=["user management"])
logger = logging.getLogger("admin.users")


def _require_owner(identity: AuthenticatedUser) -> None:
    if not identity.is_platform_admin:
        raise HTTPException(status_code=403, detail="Platform owner access required")


def _send_verification_email(email: str, code: str) -> bool:
    if settings.EMAIL_PROVIDER == "test":
        return False
    if settings.EMAIL_PROVIDER != "resend" or not settings.RESEND_API_KEY or not settings.EMAIL_FROM:
        logger.error("Email verification not sent: Resend is not configured")
        return False
    try:
        response = httpx.post(
            "https://api.resend.com/emails",
            headers={"Authorization": f"Bearer {settings.RESEND_API_KEY}", "Content-Type": "application/json"},
            json={
                "from": settings.EMAIL_FROM,
                "to": [email],
                "subject": "Verify your Discharge Summary account",
                "text": f"Your email verification code is {code}. It expires in 10 minutes.",
                "html": f"<p>Your email verification code is:</p><p style='font-size:28px;font-weight:700;letter-spacing:8px'>{code}</p><p>It expires in 10 minutes.</p>",
            },
            timeout=15,
        )
        response.raise_for_status()
        return True
    except Exception:
        logger.exception("Account verification email failed")
        return False


def _response(user: User) -> AdminUserResponse:
    return AdminUserResponse(
        user_id=user.id, username=user.username or "", email=user.email or "",
        phone=user.phone or "", status=user.status, email_verified=user.email_verified,
    )


@router.get("", response_model=list[AdminUserResponse])
def list_users(
    identity: AuthenticatedUser = Depends(get_authenticated_user),
    db: Session = Depends(get_db),
):
    _require_owner(identity)
    users = db.scalars(select(User).where(User.id != identity.user.id).order_by(User.created_at.desc())).all()
    return [_response(user) for user in users]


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
    email = str(payload.email).strip().lower()
    username = payload.username.strip().lower()
    if email == settings.PLATFORM_ADMIN_EMAIL.strip().lower():
        raise HTTPException(status_code=409, detail="The platform owner email is reserved")
    try:
        phone = normalize_phone(payload.phone)
    except InvalidPhoneNumber as exc:
        raise HTTPException(status_code=422, detail={"field": "phone", "message": "Enter a valid mobile number, including the country code (for example, +91 98765 43210)."}) from exc
    if db.scalar(select(User).where(User.username == username)):
        raise HTTPException(status_code=409, detail={"field": "username", "message": "This username is already in use."})
    if db.scalar(select(User).where(User.email == email)):
        raise HTTPException(status_code=409, detail={"field": "email", "message": "An account with this email already exists."})
    if db.scalar(select(User).where(User.phone == phone)):
        raise HTTPException(status_code=409, detail={"field": "phone", "message": "This mobile number is already registered."})

    code = generate_otp()
    now = datetime.now(timezone.utc)
    user = User(
        email=email, username=username, phone=phone, password_hash=hash_password(payload.password),
        status="invited", email_verified=False, email_verification_hash=otp_hash(code),
        email_verification_expires_at=now + timedelta(minutes=10), email_verification_attempts=0,
    )
    tenant = Tenant(name=f"{username}'s workspace", status="active", timezone="Asia/Kolkata")
    db.add_all([user, tenant])
    try:
        db.flush()
        db.add(TenantMembership(tenant_id=tenant.id, user_id=user.id, role="doctor", status="invited"))
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        # Re-check after rollback to identify a concurrent duplicate without leaking DB details.
        duplicate_field = None
        duplicate_message = "This account conflicts with an existing record. Check the username, email and mobile number."
        if db.scalar(select(User).where(User.username == username)):
            duplicate_field, duplicate_message = "username", "This username is already in use."
        elif db.scalar(select(User).where(User.email == email)):
            duplicate_field, duplicate_message = "email", "An account with this email already exists."
        elif db.scalar(select(User).where(User.phone == phone)):
            duplicate_field, duplicate_message = "phone", "This mobile number is already registered."
        detail = {"field": duplicate_field, "message": duplicate_message} if duplicate_field else duplicate_message
        raise HTTPException(status_code=409, detail=detail) from exc

    sent = _send_verification_email(email, code)
    response.headers["Cache-Control"] = "no-store"
    result = _response(user)
    result.email_sent = sent
    # In local/test mode only, return the code so the flow can be exercised without an email provider.
    if settings.APP_ENV.lower() in {"development", "test"} and not sent:
        result.verification_code = code
    return result


@router.post("/verify-email", response_model=AdminUserResponse)
def verify_user_email(
    payload: EmailVerifyRequest,
    _origin: None = Depends(require_trusted_origin),
    identity: AuthenticatedUser = Depends(get_authenticated_user),
    db: Session = Depends(get_db),
):
    _require_owner(identity)
    email = str(payload.email).strip().lower()
    user = db.scalar(select(User).where(User.email == email))
    now = datetime.now(timezone.utc)
    if user is None or user.email_verified or not user.email_verification_hash or not user.email_verification_expires_at or user.email_verification_expires_at <= now or user.email_verification_attempts >= 5:
        raise HTTPException(status_code=400, detail="Verification code is invalid or expired")
    if not secrets.compare_digest(user.email_verification_hash, otp_hash(payload.code)):
        user.email_verification_attempts += 1
        db.commit()
        raise HTTPException(status_code=400, detail="Verification code is incorrect")
    user.email_verified = True
    user.status = "active"
    user.email_verification_hash = None
    user.email_verification_expires_at = None
    membership = db.scalar(select(TenantMembership).where(TenantMembership.user_id == user.id))
    if membership:
        membership.status = "active"
    db.commit()
    return _response(user)


@router.post("/{user_id}/resend-verification", response_model=AdminUserResponse)
def resend_verification(
    user_id: UUID,
    response: Response,
    _origin: None = Depends(require_trusted_origin),
    identity: AuthenticatedUser = Depends(get_authenticated_user),
    db: Session = Depends(get_db),
):
    _require_owner(identity)
    user = db.get(User, user_id)
    if user is None or user.email_verified or user.status == "disabled":
        raise HTTPException(status_code=404, detail="Pending user not found")
    now = datetime.now(timezone.utc)
    if user.email_verification_expires_at and user.email_verification_expires_at > now + timedelta(minutes=9):
        raise HTTPException(status_code=429, detail="Please wait before requesting another verification code")
    code = generate_otp()
    user.email_verification_hash = otp_hash(code)
    user.email_verification_expires_at = now + timedelta(minutes=10)
    user.email_verification_attempts = 0
    db.commit()
    sent = _send_verification_email(user.email or "", code)
    response.headers["Cache-Control"] = "no-store"
    result = _response(user)
    result.email_sent = sent
    if settings.APP_ENV.lower() in {"development", "test"} and not sent:
        result.verification_code = code
    return result


@router.post("/{user_id}/disable", status_code=204)
def disable_user(
    user_id: UUID,
    _origin: None = Depends(require_trusted_origin),
    identity: AuthenticatedUser = Depends(get_authenticated_user),
    db: Session = Depends(get_db),
):
    _require_owner(identity)
    user = db.get(User, user_id)
    if user is None or user.id == identity.user.id:
        raise HTTPException(status_code=404, detail="User not found")
    user.status = "disabled"
    for membership in user.memberships:
        membership.status = "suspended"
    db.commit()
    return Response(status_code=204)
