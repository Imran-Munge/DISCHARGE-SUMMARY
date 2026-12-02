from __future__ import annotations

import hashlib
import logging
import secrets
from datetime import datetime, timedelta, timezone
from uuid import UUID, uuid4

from fastapi import APIRouter, Depends, HTTPException, Request, Response, status
from fastapi.responses import JSONResponse
from sqlalchemy import delete, func, select, update
from sqlalchemy.dialects.postgresql import insert as postgresql_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.exc import IntegrityError, SQLAlchemyError
from sqlalchemy.orm import Session

from app.core.authz import AuthenticatedUser, get_authenticated_user, require_trusted_origin, token_digest
from app.core.config import settings
from app.core.provider_auth import (
    InvalidProviderToken,
    ProviderConfigurationError,
    ProviderUnavailable,
    VerifiedIdentity,
    provider_token_verifier,
)
from app.db.dependencies import get_db
from app.db.session import SessionLocal
from app.models import (
    AuthChallenge,
    AuthSession,
    ExternalIdentity,
    PlatformAdmin,
    Tenant,
    TenantInvitation,
    TenantMembership,
    User,
    OtpChallenge,
    SmsSendCounter,
    PasswordResetToken,
)
from app.schemas.auth import (
    AppleLoginRequest,
    ChallengeResponse,
    CurrentUserResponse,
    GoogleLoginRequest,
    LegalAcceptanceRequest,
    LegalAcceptanceResponse,
    LoginResponse,
    MembershipSummary,
    OtpSendRequest,
    OtpSendResponse,
    OtpVerifyRequest,
    PasswordLoginRequest,
    PasswordResetRequest,
    PasswordResetConfirmRequest,
    PhonePasswordResetVerifyRequest,
    InvitationAcceptRequest,
)
from app.services.audit import record_event
from app.services.otp import InvalidPhoneNumber, generate_otp, get_sms_sender, normalize_phone, otp_hash, verify_otp_hash
from app.services.passwords import hash_password, verify_password

router = APIRouter(prefix="/v1/auth", tags=["authentication"])
CHALLENGE_TTL = timedelta(minutes=5)
logger = logging.getLogger("auth.google")

GENERIC_OTP_RESPONSE = OtpSendResponse(status="accepted")


def _digest(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def _audit_failure(action: str, reason: str, request_id: str | None = None) -> None:
    with SessionLocal() as audit_db:
        record_event(
            audit_db,
            action=action,
            resource_type="authentication",
            outcome="denied",
            reason_code=reason,
            request_id=request_id,
        )
        audit_db.commit()


def _provider_ready(provider: str) -> None:
    try:
        provider_token_verifier.audiences(provider)
        if provider == "apple" and not provider_token_verifier._apple_exchange_configured():
            raise ProviderConfigurationError("Apple sign-in is not fully configured")
    except ProviderConfigurationError as exc:
        raise HTTPException(status_code=503, detail="Sign-in provider is not configured") from exc


@router.post("/challenges/{provider}", response_model=ChallengeResponse)
def create_challenge(
    provider: str,
    request: Request,
    response: Response,
    _origin: None = Depends(require_trusted_origin),
    db: Session = Depends(get_db),
) -> ChallengeResponse:
    if provider not in {"google", "apple"}:
        raise HTTPException(status_code=404, detail="Provider not found")
    _provider_ready(provider)
    now = datetime.now(timezone.utc)
    raw_nonce = secrets.token_urlsafe(32)
    # Apple expects the SHA-256 nonce value in the authorization request; Google expects raw.
    nonce = _digest(raw_nonce) if provider == "apple" else raw_nonce
    state = secrets.token_urlsafe(32)
    challenge = AuthChallenge(
        provider=provider,
        nonce_hash=_digest(nonce),
        state_hash=_digest(state),
        expires_at=now + CHALLENGE_TTL,
    )
    db.add(challenge)
    db.commit()
    response.headers["Cache-Control"] = "no-store"
    response.headers["Pragma"] = "no-cache"
    return ChallengeResponse(challenge_id=challenge.id, nonce=nonce, state=state, expires_at=challenge.expires_at)


def _consume_challenge(db: Session, provider: str, challenge_id: UUID, state: str) -> AuthChallenge:
    challenge = db.get(AuthChallenge, challenge_id)
    now = datetime.now(timezone.utc)
    if (
        challenge is None
        or challenge.provider != provider
        or challenge.consumed_at is not None
        or challenge.expires_at <= now
        or not secrets.compare_digest(challenge.state_hash, _digest(state))
    ):
        raise HTTPException(status_code=401, detail="Sign-in challenge is invalid or expired")
    return challenge


def _mark_challenge_consumed(db: Session, challenge: AuthChallenge) -> None:
    result = db.execute(
        update(AuthChallenge)
        .where(
            AuthChallenge.id == challenge.id,
            AuthChallenge.consumed_at.is_(None),
            AuthChallenge.expires_at > datetime.now(timezone.utc),
        )
        .values(consumed_at=datetime.now(timezone.utc))
    )
    if result.rowcount != 1:
        raise HTTPException(status_code=401, detail="Sign-in challenge has already been used")


def _is_configured_platform_owner(identity: VerifiedIdentity) -> bool:
    configured_email = settings.PLATFORM_ADMIN_EMAIL.strip().lower()
    return bool(
        configured_email
        and identity.provider == "google"
        and identity.email
        and identity.email_verified
        and secrets.compare_digest(identity.email.strip().lower(), configured_email)
    )


def _resolve_user(db: Session, identity: VerifiedIdentity) -> User:
    # Google sign-in is reserved for the single configured platform owner.
    if not _is_configured_platform_owner(identity):
        raise HTTPException(status_code=403, detail="Use your hospital invitation PIN and password to sign in")

    external_identity = db.scalar(
        select(ExternalIdentity).where(
            ExternalIdentity.provider == "google",
            ExternalIdentity.provider_subject == identity.subject,
        )
    )
    if external_identity is not None:
        user = external_identity.user
        if not user.email or user.email.strip().lower() != identity.email.strip().lower():
            raise HTTPException(status_code=409, detail="Google identity is linked to a different account")
        if user.status != "active":
            raise HTTPException(status_code=403, detail="Account is disabled or inactive")
    else:
        verified_email = identity.email.strip().lower()
        user = db.scalar(select(User).where(func.lower(User.email) == verified_email))
        if user is None:
            user = User(email=verified_email, status="active")
            db.add(user)
            db.flush()
        elif user.status == "disabled":
            raise HTTPException(status_code=403, detail="Account is disabled")
        existing_google = db.scalar(
            select(ExternalIdentity).where(
                ExternalIdentity.user_id == user.id,
                ExternalIdentity.provider == "google",
            )
        )
        if existing_google is not None and existing_google.provider_subject != identity.subject:
            raise HTTPException(status_code=409, detail="A different Google account is already linked")
        if existing_google is None:
            db.add(ExternalIdentity(user_id=user.id, provider="google", provider_subject=identity.subject))

    user.status = "active"
    admin_record = db.get(PlatformAdmin, user.id)
    if admin_record is None:
        db.add(PlatformAdmin(user_id=user.id))
        # Make the new admin row visible to the membership bypass check in _login.
        db.flush()
        record_event(
            db, action="platform_admin.owner_login", resource_type="platform_admin", outcome="success",
            actor_user_id=user.id, actor_type="platform_admin", resource_id=user.id,
        )
    elif admin_record.revoked_at is not None:
        admin_record.revoked_at = None
    return user


def _current_user_response(
    db: Session,
    user: User,
    *,
    is_platform_admin: bool | None = None,
) -> CurrentUserResponse:
    rows = db.execute(
        select(Tenant.id, Tenant.name, TenantMembership.role)
        .join(TenantMembership, TenantMembership.tenant_id == Tenant.id)
        .where(TenantMembership.user_id == user.id, TenantMembership.status == "active", Tenant.status == "active")
        .order_by(Tenant.name)
    ).all()
    if is_platform_admin is None:
        admin_record = db.get(PlatformAdmin, user.id)
        is_owner_email = bool(user.email and user.email.strip().lower() == settings.PLATFORM_ADMIN_EMAIL.strip().lower())
        is_platform_admin = admin_record is not None and admin_record.revoked_at is None and is_owner_email
    return CurrentUserResponse(
        user_id=user.id,
        email=user.email,
        memberships=[MembershipSummary(tenant_id=row.id, tenant_name=row.name, role=row.role) for row in rows],
        is_platform_admin=is_platform_admin,
    )


def _login(
    *, provider: str, token: str, challenge_id: UUID, state: str,
    db: Session, request: Request, response: Response,
) -> LoginResponse:
    challenge = _consume_challenge(db, provider, challenge_id, state)
    # ProviderTokenVerifier compares the signed nonce claim's digest with the one-time challenge.
    try:
        identity = _verify_identity(provider, token, challenge.nonce_hash)
    except ProviderConfigurationError as exc:
        db.rollback()
        _audit_failure("auth.login", "provider_not_configured", request.headers.get("x-request-id"))
        raise HTTPException(status_code=503, detail="Sign-in provider is not configured") from exc
    except ProviderUnavailable as exc:
        db.rollback()
        _audit_failure("auth.login", "provider_unavailable", request.headers.get("x-request-id"))
        raise HTTPException(status_code=503, detail="Sign-in provider is temporarily unavailable") from exc
    except InvalidProviderToken as exc:
        db.rollback()
        _audit_failure("auth.login", "invalid_provider_token", request.headers.get("x-request-id"))
        logger.warning(
            "%s authentication rejected reason=GOOGLE_TOKEN_INVALID request_id=%s",
            provider.capitalize(),
            request.headers.get("x-request-id"),
        )
        raise HTTPException(status_code=401, detail="Provider identity could not be verified") from exc

    try:
        _mark_challenge_consumed(db, challenge)
        user = _resolve_user(db, identity)
        admin_record = db.get(PlatformAdmin, user.id)
        platform_admin = admin_record is not None and admin_record.revoked_at is None
        active_membership_count = db.scalar(
            select(func.count()).select_from(TenantMembership)
            .join(Tenant, Tenant.id == TenantMembership.tenant_id)
            .where(TenantMembership.user_id == user.id, TenantMembership.status == "active", Tenant.status == "active")
        )
        if not platform_admin and not active_membership_count:
            raise HTTPException(status_code=403, detail="No active hospital membership")

        session_token = secrets.token_urlsafe(48)
        expires_at = datetime.now(timezone.utc) + timedelta(seconds=settings.AUTH_SESSION_TTL_SECONDS)
        auth_session = AuthSession(user_id=user.id, token_hash=token_digest(session_token), expires_at=expires_at)
        db.add(auth_session)
        db.flush()
        record_event(
            db,
            action="auth.login",
            resource_type="auth_session",
            outcome="success",
            actor_user_id=user.id,
            actor_type="platform_admin" if platform_admin else "user",
            resource_id=auth_session.id,
            request_id=request.headers.get("x-request-id"),
        )
        user_response = _current_user_response(db, user)
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        _audit_failure("auth.login", "identity_or_invitation_conflict", request.headers.get("x-request-id"))
        raise HTTPException(status_code=409, detail="Account or invitation could not be linked") from exc
    except HTTPException as exc:
        db.rollback()
        _audit_failure("auth.login", "onboarding_or_access_denied", request.headers.get("x-request-id"))
        raise exc

    response.headers["Cache-Control"] = "no-store"
    response.headers["Pragma"] = "no-cache"
    response.set_cookie(
        key=settings.AUTH_COOKIE_NAME,
        value=session_token,
        max_age=settings.AUTH_SESSION_TTL_SECONDS,
        httponly=True,
        secure=settings.AUTH_COOKIE_SECURE or settings.APP_ENV.lower() not in {"development", "test"} or settings.AUTH_COOKIE_SAMESITE == "none",
        samesite=settings.AUTH_COOKIE_SAMESITE,
        path="/",
    )
    return LoginResponse(user=user_response)


def _verify_identity(provider: str, token: str, nonce_hash: str) -> VerifiedIdentity:
    import asyncio

    return asyncio.run(provider_token_verifier.verify(provider, token, expected_nonce_hash=nonce_hash))


@router.post("/google", response_model=LoginResponse)
def google_login(
    payload: GoogleLoginRequest,
    request: Request,
    response: Response,
    _origin: None = Depends(require_trusted_origin),
    db: Session = Depends(get_db),
) -> LoginResponse:
    try:
        return _login(
            provider="google", token=payload.id_token, challenge_id=payload.challenge_id,
            state=payload.state,
            db=db, request=request, response=response,
        )
    except HTTPException as exc:
        if exc.status_code not in {401, 403}:
            raise
        reason_by_detail = {
            "Invitation is invalid or expired": "INVITATION_INVALID",
            "Hospital workspace is not active": "INVITATION_TENANT_INACTIVE",
            "Provider account does not match invitation": "INVITATION_EMAIL_MISMATCH",
            "Account is disabled": "ACCOUNT_DISABLED",
            "Membership is not active": "MEMBERSHIP_INACTIVE",
            "Account is disabled or inactive": "ACCOUNT_DISABLED",
            "Hospital access requires an invitation": "INVITATION_MISSING",
            "No active hospital membership": "MEMBERSHIP_INACTIVE",
        }
        detail = exc.detail if isinstance(exc.detail, str) else ""
        reason = reason_by_detail.get(detail, "GOOGLE_CHALLENGE_INVALID" if exc.status_code == 401 else "AUTHORIZATION_DENIED")
        logger.warning(
            "Google authentication rejected reason=%s request_id=%s",
            reason,
            request.headers.get("x-request-id"),
        )
        if settings.APP_ENV.lower() in {"development", "test"}:
            return JSONResponse(
                status_code=403,
                headers=dict(exc.headers or {}),
                content={"detail": {"code": reason, "message": detail}},
            )
        exc.detail = "Hospital authorization is required"
        raise


@router.post("/apple", response_model=LoginResponse)
async def apple_login(
    payload: AppleLoginRequest,
    request: Request,
    response: Response,
    _origin: None = Depends(require_trusted_origin),
    db: Session = Depends(get_db),
) -> LoginResponse:
    challenge = _consume_challenge(db, "apple", payload.challenge_id, payload.state)
    try:
        id_token = await provider_token_verifier.exchange_apple_code(payload.authorization_code)
    except InvalidProviderToken as exc:
        db.rollback()
        _audit_failure("auth.login", "invalid_provider_token", request.headers.get("x-request-id"))
        raise HTTPException(status_code=401, detail="Provider identity could not be verified") from exc
    except ProviderConfigurationError as exc:
        db.rollback()
        _audit_failure("auth.login", "provider_not_configured", request.headers.get("x-request-id"))
        raise HTTPException(status_code=503, detail="Sign-in provider is not configured") from exc
    except ProviderUnavailable as exc:
        db.rollback()
        _audit_failure("auth.login", "provider_unavailable", request.headers.get("x-request-id"))
        raise HTTPException(status_code=503, detail="Sign-in provider is temporarily unavailable") from exc
    try:
        identity = await provider_token_verifier.verify("apple", id_token, challenge.nonce_hash)
    except InvalidProviderToken as exc:
        db.rollback()
        _audit_failure("auth.login", "invalid_provider_token", request.headers.get("x-request-id"))
        raise HTTPException(status_code=401, detail="Provider identity could not be verified") from exc
    except (ProviderUnavailable, ProviderConfigurationError) as exc:
        db.rollback()
        _audit_failure("auth.login", "provider_unavailable", request.headers.get("x-request-id"))
        raise HTTPException(status_code=503, detail="Sign-in provider is temporarily unavailable") from exc

    # Reuse the already verified claims in the normal local-account/session path.
    return _login_verified(
        provider="apple", identity=identity, challenge=challenge, state=payload.state,
        db=db, request=request, response=response,
    )


def _login_verified(
    *, provider: str, identity: VerifiedIdentity, challenge: AuthChallenge, state: str,
    db: Session, request: Request, response: Response,
) -> LoginResponse:
    if not secrets.compare_digest(challenge.state_hash, _digest(state)):
        raise HTTPException(status_code=401, detail="Sign-in challenge is invalid")
    try:
        _mark_challenge_consumed(db, challenge)
        user = _resolve_user(db, identity)
        admin_record = db.get(PlatformAdmin, user.id)
        platform_admin = admin_record is not None and admin_record.revoked_at is None
        active_membership_count = db.scalar(
            select(func.count()).select_from(TenantMembership)
            .join(Tenant, Tenant.id == TenantMembership.tenant_id)
            .where(TenantMembership.user_id == user.id, TenantMembership.status == "active", Tenant.status == "active")
        )
        if not platform_admin and not active_membership_count:
            raise HTTPException(status_code=403, detail="No active hospital membership")
        token = secrets.token_urlsafe(48)
        expires_at = datetime.now(timezone.utc) + timedelta(seconds=settings.AUTH_SESSION_TTL_SECONDS)
        auth_session = AuthSession(user_id=user.id, token_hash=token_digest(token), expires_at=expires_at)
        db.add(auth_session)
        db.flush()
        record_event(
            db, action="auth.login", resource_type="auth_session", outcome="success",
            actor_user_id=user.id, actor_type="platform_admin" if platform_admin else "user",
            resource_id=auth_session.id, request_id=request.headers.get("x-request-id"),
        )
        user_response = _current_user_response(db, user)
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        _audit_failure("auth.login", "identity_or_invitation_conflict", request.headers.get("x-request-id"))
        raise HTTPException(status_code=409, detail="Account or invitation could not be linked") from exc
    except HTTPException as exc:
        db.rollback()
        _audit_failure("auth.login", "onboarding_or_access_denied", request.headers.get("x-request-id"))
        raise exc
    response.headers["Cache-Control"] = "no-store"
    response.headers["Pragma"] = "no-cache"
    response.set_cookie(
        key=settings.AUTH_COOKIE_NAME,
        value=token,
        max_age=settings.AUTH_SESSION_TTL_SECONDS,
        httponly=True,
        secure=settings.AUTH_COOKIE_SECURE or settings.APP_ENV.lower() not in {"development", "test"} or settings.AUTH_COOKIE_SAMESITE == "none",
        samesite=settings.AUTH_COOKIE_SAMESITE,
        path="/",
    )
    return LoginResponse(user=user_response)


def _request_ip(request: Request) -> str:
    return request.client.host if request.client else "unknown"


def _increment_password_login_counter(
    db: Session,
    scope: str,
    scope_key: str,
    window_seconds: int,
    now: datetime,
) -> int:
    window_start_epoch = int(now.timestamp()) // window_seconds * window_seconds
    window_started_at = datetime.fromtimestamp(window_start_epoch, timezone.utc)
    values = {
        "scope": scope,
        "scope_key": scope_key,
        "window_started_at": window_started_at,
        "window_expires_at": window_started_at + timedelta(seconds=window_seconds),
        "send_count": 1,
    }
    table = SmsSendCounter.__table__
    dialect = db.get_bind().dialect.name
    if dialect == "postgresql":
        statement = postgresql_insert(table).values(**values)
    elif dialect == "sqlite":
        statement = sqlite_insert(table).values(**values)
    else:
        raise RuntimeError("Password login throttling requires PostgreSQL or SQLite")
    statement = statement.on_conflict_do_update(
        index_elements=[
            table.c.scope,
            table.c.scope_key,
            table.c.window_started_at,
        ],
        set_={"send_count": table.c.send_count + 1},
    ).returning(table.c.send_count)
    return int(db.execute(statement).scalar_one())


def _password_login_allowed(
    db: Session,
    username: str,
    user: User | None,
    ip_address: str,
    now: datetime,
) -> tuple[bool, str]:
    db.execute(delete(SmsSendCounter).where(SmsSendCounter.window_expires_at <= now))
    user_key = _digest(
        f"account:{user.id}" if user is not None else f"username:{username}"
    )
    ip_key = _digest(f"ip:{ip_address}")
    user_attempts = _increment_password_login_counter(
        db, "login_username", user_key, settings.PASSWORD_LOGIN_USER_WINDOW_SECONDS, now
    )
    ip_attempts = _increment_password_login_counter(
        db, "login_ip", ip_key, settings.PASSWORD_LOGIN_IP_WINDOW_SECONDS, now
    )
    return (
        user_attempts <= settings.PASSWORD_LOGIN_USER_LIMIT
        and ip_attempts <= settings.PASSWORD_LOGIN_IP_LIMIT,
        user_key,
    )


def _active_rate_counter(
    db: Session,
    scope: str,
    scope_key: str,
    window_seconds: int,
    now: datetime,
) -> SmsSendCounter:
    counter = db.scalar(
        select(SmsSendCounter)
        .where(
            SmsSendCounter.scope == scope,
            SmsSendCounter.scope_key == scope_key,
            SmsSendCounter.window_expires_at > now,
        )
        .order_by(SmsSendCounter.window_started_at.desc())
        .limit(1)
    )
    if counter is None:
        counter = SmsSendCounter(
            scope=scope,
            scope_key=scope_key,
            window_started_at=now,
            window_expires_at=now + timedelta(seconds=window_seconds),
            send_count=0,
        )
        db.add(counter)
        db.flush()
    return counter


def _otp_send_allowed(db: Session, phone: str, ip_address: str, now: datetime) -> bool:
    phone_counter = _active_rate_counter(
        db, "phone", phone, settings.OTP_PHONE_SEND_WINDOW_SECONDS, now
    )
    ip_counter = _active_rate_counter(
        db, "ip", ip_address, settings.OTP_IP_SEND_WINDOW_SECONDS, now
    )
    return (
        phone_counter.send_count < settings.OTP_PHONE_SEND_LIMIT
        and ip_counter.send_count < settings.OTP_IP_SEND_LIMIT
    )


def _otp_recipient_is_allowed(db: Session, phone: str) -> bool:
    user = db.scalar(select(User).where(User.phone == phone, User.status == "active"))
    if user is not None:
        platform_admin = db.get(PlatformAdmin, user.id)
        membership_count = db.scalar(
            select(func.count())
            .select_from(TenantMembership)
            .join(Tenant, Tenant.id == TenantMembership.tenant_id)
            .where(
                TenantMembership.user_id == user.id,
                TenantMembership.status == "active",
                Tenant.status == "active",
            )
        )
        if platform_admin is not None or membership_count:
            return True

    invitation = db.scalar(
        select(TenantInvitation)
        .join(Tenant, Tenant.id == TenantInvitation.tenant_id)
        .where(
            TenantInvitation.phone == phone,
            TenantInvitation.accepted_at.is_(None),
            TenantInvitation.expires_at > datetime.now(timezone.utc),
            Tenant.status == "active",
        )
    )
    return invitation is not None


@router.post("/otp/send", response_model=OtpSendResponse)
def send_otp(
    payload: OtpSendRequest,
    request: Request,
    response: Response,
    db: Session = Depends(get_db),
) -> OtpSendResponse:
    try:
        phone = normalize_phone(payload.phone)
    except InvalidPhoneNumber as exc:
        raise HTTPException(status_code=422, detail="Invalid phone number") from exc

    now = datetime.now(timezone.utc)
    if not _otp_send_allowed(db, phone, _request_ip(request), now):
        db.rollback()
        record_event(db, action="auth.otp.send", resource_type="otp_challenge", outcome="denied", reason_code="rate_limited", request_id=request.headers.get("x-request-id"))
        db.commit()
        return GENERIC_OTP_RESPONSE

    latest = db.scalar(
        select(OtpChallenge)
        .where(
            OtpChallenge.phone == phone,
            OtpChallenge.purpose == payload.purpose,
            OtpChallenge.consumed_at.is_(None),
        )
        .order_by(OtpChallenge.created_at.desc())
        .limit(1)
    )
    if latest is not None and latest.resend_at > now:
        retry_after = max(0, int((latest.resend_at - now).total_seconds()))
        return OtpSendResponse(status="accepted", challenge_id=latest.id, retry_after_seconds=retry_after)

    if not _otp_recipient_is_allowed(db, phone):
        db.rollback()
        record_event(db, action="auth.otp.send", resource_type="otp_challenge", outcome="denied", reason_code="recipient_not_eligible", request_id=request.headers.get("x-request-id"))
        db.commit()
        return GENERIC_OTP_RESPONSE

    code = generate_otp()
    if latest is None:
        challenge = OtpChallenge(
            phone=phone,
            otp_hash=otp_hash(code),
            purpose=payload.purpose,
            expires_at=now + timedelta(seconds=settings.OTP_TTL_SECONDS),
            resend_at=now + timedelta(seconds=settings.OTP_RESEND_COOLDOWN_SECONDS),
        )
        db.add(challenge)
    else:
        challenge = latest
        challenge.otp_hash = otp_hash(code)
        challenge.expires_at = now + timedelta(seconds=settings.OTP_TTL_SECONDS)
        challenge.resend_at = now + timedelta(seconds=settings.OTP_RESEND_COOLDOWN_SECONDS)
        challenge.attempt_count = 0

    phone_counter = _active_rate_counter(db, "phone", phone, settings.OTP_PHONE_SEND_WINDOW_SECONDS, now)
    ip_counter = _active_rate_counter(db, "ip", _request_ip(request), settings.OTP_IP_SEND_WINDOW_SECONDS, now)
    phone_counter.send_count += 1
    ip_counter.send_count += 1
    try:
        get_sms_sender().send(phone, code)
    except Exception as exc:
        db.rollback()
        record_event(db, action="auth.otp.send", resource_type="otp_challenge", outcome="failure", reason_code="sms_delivery_failed", request_id=request.headers.get("x-request-id"))
        db.commit()
        raise HTTPException(status_code=503, detail="OTP delivery is temporarily unavailable") from exc
    record_event(db, action="auth.otp.send", resource_type="otp_challenge", outcome="success", request_id=request.headers.get("x-request-id"))
    db.commit()
    return OtpSendResponse(status="otp_sent", challenge_id=challenge.id, retry_after_seconds=settings.OTP_RESEND_COOLDOWN_SECONDS)


def _accept_phone_invitation(db: Session, phone: str, code: str | None, user: User) -> None:
    if not code:
        return
    invitation = db.scalar(
        select(TenantInvitation).where(TenantInvitation.token_hash == _digest(code))
    )
    if (
        invitation is None
        or invitation.accepted_at is not None
        or invitation.expires_at <= datetime.now(timezone.utc)
        or invitation.phone != phone
    ):
        raise HTTPException(status_code=403, detail="Invitation is invalid or expired")
    tenant = db.get(Tenant, invitation.tenant_id)
    if tenant is None or tenant.status != "active":
        raise HTTPException(status_code=403, detail="Hospital workspace is not active")
    membership = db.scalar(
        select(TenantMembership).where(
            TenantMembership.tenant_id == invitation.tenant_id,
            TenantMembership.user_id == user.id,
        )
    )
    if membership is None:
        db.add(TenantMembership(tenant_id=invitation.tenant_id, user_id=user.id, role=invitation.role, status="active"))
    elif membership.status != "active":
        raise HTTPException(status_code=403, detail="Membership is not active")
    invitation.accepted_at = datetime.now(timezone.utc)
    invitation.accepted_by_user_id = user.id


@router.post("/otp/verify", response_model=LoginResponse)
def verify_otp(
    payload: OtpVerifyRequest,
    request: Request,
    response: Response,
    db: Session = Depends(get_db),
) -> LoginResponse:
    try:
        phone = normalize_phone(payload.phone)
    except InvalidPhoneNumber as exc:
        raise HTTPException(status_code=422, detail="Invalid phone number") from exc
    challenge = db.get(OtpChallenge, payload.challenge_id)
    now = datetime.now(timezone.utc)
    if (
        challenge is None
        or challenge.phone != phone
        or challenge.purpose != "login"
        or challenge.consumed_at is not None
    ):
        raise HTTPException(status_code=401, detail="Verification code is invalid or expired")
    if challenge.expires_at <= now:
        raise HTTPException(status_code=401, detail="Verification code is invalid or expired")
    if challenge.attempt_count >= settings.OTP_MAX_ATTEMPTS:
        raise HTTPException(status_code=401, detail="Verification code is invalid or expired")
    challenge.attempt_count += 1
    if not verify_otp_hash(payload.code, challenge.otp_hash):
        db.commit()
        raise HTTPException(status_code=401, detail="Verification code is invalid or expired")

    user = db.scalar(select(User).where(User.phone == phone, User.status == "active"))
    if user is None:
        invitation = db.scalar(
            select(TenantInvitation)
            .join(Tenant, Tenant.id == TenantInvitation.tenant_id)
            .where(
                TenantInvitation.phone == phone,
                TenantInvitation.accepted_at.is_(None),
                TenantInvitation.expires_at > now,
                Tenant.status == "active",
                TenantInvitation.token_hash == _digest(payload.invitation_code or ""),
            )
        )
        if invitation is None:
            db.rollback()
            raise HTTPException(status_code=403, detail="Hospital access requires an invitation or active membership")
        user = User(phone=phone, status="active")
        db.add(user)
        db.flush()
        db.add(ExternalIdentity(user_id=user.id, provider="sms", provider_subject=phone))
        _accept_phone_invitation(db, phone, payload.invitation_code, user)
    else:
        _accept_phone_invitation(db, phone, payload.invitation_code, user)

    active_membership = db.scalar(
        select(func.count())
        .select_from(TenantMembership)
        .join(Tenant, Tenant.id == TenantMembership.tenant_id)
        .where(TenantMembership.user_id == user.id, TenantMembership.status == "active", Tenant.status == "active")
    )
    platform_admin = db.get(PlatformAdmin, user.id)
    if not active_membership and (platform_admin is None or platform_admin.revoked_at is not None):
        db.rollback()
        raise HTTPException(status_code=403, detail="Hospital access requires an invitation or active membership")

    challenge.consumed_at = now
    session_token = secrets.token_urlsafe(48)
    expires_at = now + timedelta(seconds=settings.AUTH_SESSION_TTL_SECONDS)
    auth_session = AuthSession(user_id=user.id, token_hash=token_digest(session_token), expires_at=expires_at)
    db.add(auth_session)
    db.flush()
    record_event(db, action="auth.login", resource_type="auth_session", outcome="success", actor_user_id=user.id, actor_type="user", resource_id=auth_session.id, request_id=request.headers.get("x-request-id"))
    user_response = _current_user_response(db, user)
    db.commit()
    response.headers["Cache-Control"] = "no-store"
    response.headers["Pragma"] = "no-cache"
    response.set_cookie(
        key=settings.AUTH_COOKIE_NAME,
        value=session_token,
        max_age=settings.AUTH_SESSION_TTL_SECONDS,
        httponly=True,
        secure=settings.AUTH_COOKIE_SECURE or settings.APP_ENV.lower() not in {"development", "test"} or settings.AUTH_COOKIE_SAMESITE == "none",
        samesite=settings.AUTH_COOKIE_SAMESITE,
        path="/",
    )
    return LoginResponse(user=user_response)


def _set_session(response: Response, db: Session, user: User, request: Request) -> None:
    token = secrets.token_urlsafe(48)
    now = datetime.now(timezone.utc)
    auth_session = AuthSession(
        user_id=user.id,
        token_hash=token_digest(token),
        expires_at=now + timedelta(seconds=settings.AUTH_SESSION_TTL_SECONDS),
    )
    db.add(auth_session)
    db.flush()
    record_event(
        db,
        action="auth.login",
        resource_type="auth_session",
        outcome="success",
        actor_user_id=user.id,
        actor_type="user",
        resource_id=auth_session.id,
        request_id=request.headers.get("x-request-id"),
    )
    response.set_cookie(
        key=settings.AUTH_COOKIE_NAME,
        value=token,
        max_age=settings.AUTH_SESSION_TTL_SECONDS,
        httponly=True,
        secure=settings.AUTH_COOKIE_SECURE or settings.APP_ENV.lower() not in {"development", "test"} or settings.AUTH_COOKIE_SAMESITE == "none",
        samesite=settings.AUTH_COOKIE_SAMESITE,
        path="/",
    )


def _has_access(db: Session, user: User) -> bool:
    platform_admin = db.get(PlatformAdmin, user.id)
    if (
        platform_admin is not None
        and platform_admin.revoked_at is None
        and user.email is not None
        and user.email.strip().lower() == settings.PLATFORM_ADMIN_EMAIL.strip().lower()
    ):
        return True
    return bool(db.scalar(
        select(func.count())
        .select_from(TenantMembership)
        .join(Tenant, Tenant.id == TenantMembership.tenant_id)
        .where(
            TenantMembership.user_id == user.id,
            TenantMembership.status == "active",
            Tenant.status == "active",
        )
    ))


@router.post("/invitations/accept", response_model=LoginResponse)
def accept_email_invitation(
    payload: InvitationAcceptRequest,
    request: Request,
    response: Response,
    _origin: None = Depends(require_trusted_origin),
    db: Session = Depends(get_db),
) -> LoginResponse:
    email = str(payload.email).strip().lower()
    now = datetime.now(timezone.utc)
    invitations = db.scalars(
        select(TenantInvitation)
        .where(
            func.lower(TenantInvitation.email) == email,
            TenantInvitation.accepted_at.is_(None),
            TenantInvitation.setup_pin_consumed_at.is_(None),
            TenantInvitation.setup_pin_expires_at > now,
            TenantInvitation.setup_pin_attempt_count < settings.INVITATION_PIN_MAX_ATTEMPTS,
            TenantInvitation.expires_at > now,
        )
        .order_by(TenantInvitation.created_at.desc())
        .with_for_update()
    ).all()
    invitation = next((item for item in invitations if item.setup_pin_hash and verify_otp_hash(payload.pin, item.setup_pin_hash)), None)
    if invitation is None:
        if invitations:
            invitations[0].setup_pin_attempt_count += 1
            db.commit()
        raise HTTPException(status_code=401, detail="Invitation PIN is invalid or expired")

    tenant = db.get(Tenant, invitation.tenant_id)
    if tenant is None or tenant.status != "active":
        raise HTTPException(status_code=403, detail="Hospital workspace is not active")

    user = db.scalar(select(User).where(func.lower(User.email) == email).with_for_update())
    if user is None:
        if len(payload.password) < 10:
            raise HTTPException(status_code=422, detail="New passwords must contain at least 10 characters")
        user = User(email=email, status="active", password_hash=hash_password(payload.password))
        db.add(user)
        db.flush()
    elif user.status == "disabled":
        raise HTTPException(status_code=403, detail="Account is disabled")
    elif user.password_hash:
        if not verify_password(payload.password, user.password_hash):
            invitation.setup_pin_attempt_count += 1
            db.commit()
            raise HTTPException(status_code=401, detail="This account already has a password. Enter your current password to accept this invitation.")
    else:
        if len(payload.password) < 10:
            raise HTTPException(status_code=422, detail="New passwords must contain at least 10 characters")
        user.password_hash = hash_password(payload.password)
    user.status = "active"
    user.email_verified = True

    membership = db.scalar(
        select(TenantMembership).where(
            TenantMembership.tenant_id == invitation.tenant_id,
            TenantMembership.user_id == user.id,
        )
    )
    if membership is None:
        db.add(TenantMembership(tenant_id=invitation.tenant_id, user_id=user.id, role=invitation.role, status="active"))
    elif membership.status == "suspended":
        raise HTTPException(status_code=403, detail="Hospital membership is suspended")
    else:
        membership.status = "active"

    invitation.accepted_at = now
    invitation.accepted_by_user_id = user.id
    invitation.setup_pin_consumed_at = now
    record_event(
        db, action="membership.invitation.accepted", resource_type="tenant_invitation", outcome="success",
        actor_user_id=user.id, actor_type="user", tenant_id=invitation.tenant_id, resource_id=invitation.id,
        request_id=request.headers.get("x-request-id"),
    )
    _set_session(response, db, user, request)
    user_response = _current_user_response(db, user)
    db.commit()
    response.headers["Cache-Control"] = "no-store"
    response.headers["Pragma"] = "no-cache"
    return LoginResponse(user=user_response)


@router.post("/password/login", response_model=LoginResponse)
def password_login(
    payload: PasswordLoginRequest,
    request: Request,
    response: Response,
    _origin: None = Depends(require_trusted_origin),
    db: Session = Depends(get_db),
) -> LoginResponse:
    username = payload.username.strip().lower()
    user = db.scalar(select(User).where((func.lower(User.username) == username) | (func.lower(User.email) == username)))
    now = datetime.now(timezone.utc)
    try:
        login_allowed, user_rate_key = _password_login_allowed(
            db, username, user, _request_ip(request), now
        )
    except (RuntimeError, SQLAlchemyError) as exc:
        db.rollback()
        logger.error("password_login_throttle_failed error_type=%s", type(exc).__name__)
        raise HTTPException(status_code=503, detail="Sign-in is temporarily unavailable") from exc
    if not login_allowed:
        record_event(
            db,
            action="auth.password_login",
            resource_type="authentication",
            outcome="denied",
            reason_code="rate_limited",
            request_id=request.headers.get("x-request-id"),
        )
        db.commit()
        raise HTTPException(status_code=429, detail="Too many sign-in attempts. Try again later.")

    valid_password = bool(
        user is not None
        and user.status == "active"
        and user.email_verified
        and user.password_hash
        and not (
            user.email is not None
            and user.email.strip().lower() == settings.PLATFORM_ADMIN_EMAIL.strip().lower()
        )
        and verify_password(payload.password, user.password_hash)
    )
    if not valid_password or user is None or not _has_access(db, user):
        db.commit()
        raise HTTPException(status_code=401, detail="Username or password is incorrect")
    db.execute(
        delete(SmsSendCounter).where(
            SmsSendCounter.scope == "login_username",
            SmsSendCounter.scope_key == user_rate_key,
        )
    )
    _set_session(response, db, user, request)
    user_response = _current_user_response(db, user)
    db.commit()
    response.headers["Cache-Control"] = "no-store"
    response.headers["Pragma"] = "no-cache"
    return LoginResponse(user=user_response)


@router.post("/password-reset/request", status_code=202)
def password_reset_request(payload: PasswordResetRequest, request: Request, _origin: None = Depends(require_trusted_origin), db: Session = Depends(get_db)) -> dict[str, str]:
    email = str(payload.email).strip().lower()
    user = db.scalar(select(User).where(func.lower(User.email) == email, User.status == "active"))
    if user is not None:
        token = secrets.token_urlsafe(32)
        expires_at = datetime.now(timezone.utc) + timedelta(seconds=settings.PASSWORD_RESET_TOKEN_TTL_SECONDS)
        db.add(PasswordResetToken(user_id=user.id, token_hash=token_digest(token), expires_at=expires_at))
        record_event(db, action="auth.password_reset.request", resource_type="password_reset", outcome="success", actor_user_id=user.id, actor_type="user", request_id=request.headers.get("x-request-id"))
        if settings.EMAIL_FROM and settings.EMAIL_PROVIDER == "resend" and settings.RESEND_API_KEY:
            import httpx
            separator = "&" if "?" in settings.PASSWORD_RESET_BASE_URL else "?"
            link = f"{settings.PASSWORD_RESET_BASE_URL}{separator}token={token}"
            email_response = httpx.post(
                "https://api.resend.com/emails",
                headers={"Authorization": f"Bearer {settings.RESEND_API_KEY}", "Content-Type": "application/json"},
                json={
                    "from": settings.EMAIL_FROM,
                    "to": [email],
                    "subject": "Reset your Discharge Summary password",
                    "text": f"Reset your password using this link: {link}\nThis link expires in one hour.",
                },
                timeout=15.0,
            )
            email_response.raise_for_status()
        elif settings.EMAIL_PROVIDER == "ses" and settings.EMAIL_FROM:
            import boto3
            separator = "&" if "?" in settings.PASSWORD_RESET_BASE_URL else "?"
            link = f"{settings.PASSWORD_RESET_BASE_URL}{separator}token={token}"
            boto3.client("ses", region_name=settings.SMS_REGION).send_email(
                Source=settings.EMAIL_FROM,
                Destination={"ToAddresses": [email]},
                Message={
                    "Subject": {"Data": "Reset your Discharge Summary password"},
                    "Body": {"Text": {"Data": f"Reset your password using this link: {link}\nThis link expires in one hour."}},
                },
            )
        db.commit()
    return {"status": "accepted"}


@router.post("/password-reset/confirm", response_model=LoginResponse)
def password_reset_confirm(
    payload: PasswordResetConfirmRequest,
    request: Request,
    response: Response,
    _origin: None = Depends(require_trusted_origin),
    db: Session = Depends(get_db),
) -> LoginResponse:
    now = datetime.now(timezone.utc)
    reset = db.scalar(
        select(PasswordResetToken).where(
            PasswordResetToken.token_hash == token_digest(payload.token),
            PasswordResetToken.consumed_at.is_(None),
            PasswordResetToken.expires_at > now,
        )
    )
    if reset is None:
        raise HTTPException(status_code=400, detail="Password reset link is invalid or expired")
    user = db.get(User, reset.user_id)
    if user is None or user.status != "active" or not _has_access(db, user):
        raise HTTPException(status_code=403, detail="Account is not eligible for password access")
    reset.consumed_at = now
    user.password_hash = hash_password(payload.password)
    db.execute(update(AuthSession).where(AuthSession.user_id == user.id, AuthSession.revoked_at.is_(None)).values(revoked_at=now))
    record_event(db, action="auth.password_reset.complete", resource_type="password_reset", outcome="success", actor_user_id=user.id, actor_type="user", request_id=request.headers.get("x-request-id"))
    db.commit()
    db.expunge_all()
    user = db.get(User, user.id)
    _set_session(response, db, user, request)
    user_response = _current_user_response(db, user)
    db.commit()
    return LoginResponse(user=user_response)


@router.post("/phone-password-reset/verify", response_model=LoginResponse)
def phone_password_reset_verify(
    payload: PhonePasswordResetVerifyRequest,
    request: Request,
    response: Response,
    db: Session = Depends(get_db),
) -> LoginResponse:
    try:
        phone = normalize_phone(payload.phone)
    except InvalidPhoneNumber as exc:
        raise HTTPException(status_code=422, detail="Invalid phone number") from exc
    challenge = db.get(OtpChallenge, payload.challenge_id)
    now = datetime.now(timezone.utc)
    if (
        challenge is None
        or challenge.phone != phone
        or challenge.purpose != "phone_password_reset"
        or challenge.consumed_at is not None
        or challenge.expires_at <= now
        or challenge.attempt_count >= settings.OTP_MAX_ATTEMPTS
    ):
        raise HTTPException(status_code=401, detail="Verification code is invalid or expired")
    challenge.attempt_count += 1
    if not verify_otp_hash(payload.code, challenge.otp_hash):
        db.commit()
        raise HTTPException(status_code=401, detail="Verification code is invalid or expired")
    user = db.scalar(select(User).where(User.phone == phone, User.status == "active"))
    if user is None or not _has_access(db, user):
        raise HTTPException(status_code=403, detail="Account is not eligible for password access")
    challenge.consumed_at = now
    user.password_hash = hash_password(payload.password)
    db.execute(update(AuthSession).where(AuthSession.user_id == user.id, AuthSession.revoked_at.is_(None)).values(revoked_at=now))
    record_event(db, action="auth.phone_password_reset.complete", resource_type="password_reset", outcome="success", actor_user_id=user.id, actor_type="user", request_id=request.headers.get("x-request-id"))
    _set_session(response, db, user, request)
    user_response = _current_user_response(db, user)
    db.commit()
    return LoginResponse(user=user_response)


@router.get("/me", response_model=CurrentUserResponse)
def current_user(
    identity: AuthenticatedUser = Depends(get_authenticated_user),
    db: Session = Depends(get_db),
) -> CurrentUserResponse:
    return _current_user_response(db, identity.user, is_platform_admin=identity.is_platform_admin)


@router.post("/logout", status_code=204)
def logout(
    request: Request,
    response: Response,
    identity: AuthenticatedUser = Depends(get_authenticated_user),
    _origin: None = Depends(require_trusted_origin),
    db: Session = Depends(get_db),
) -> Response:
    identity.session.revoked_at = datetime.now(timezone.utc)
    record_event(
        db, action="auth.logout", resource_type="auth_session", outcome="success",
        actor_user_id=identity.user.id,
        actor_type="platform_admin" if identity.is_platform_admin else "user",
        resource_id=identity.session.id, request_id=request.headers.get("x-request-id"),
    )
    db.commit()
    response.delete_cookie(
        key=settings.AUTH_COOKIE_NAME,
        path="/",
        httponly=True,
        secure=settings.AUTH_COOKIE_SECURE or settings.APP_ENV.lower() not in {"development", "test"} or settings.AUTH_COOKIE_SAMESITE == "none",
        samesite=settings.AUTH_COOKIE_SAMESITE,
    )
    response.status_code = status.HTTP_204_NO_CONTENT
    return response


@router.get("/me/legal-acceptance", response_model=LegalAcceptanceResponse)
def get_legal_acceptance(
    identity: AuthenticatedUser = Depends(get_authenticated_user),
    db: Session = Depends(get_db),
) -> LegalAcceptanceResponse:
    user = db.get(User, identity.user.id)
    if user is None:
        raise HTTPException(status_code=404, detail="User not found")
    return LegalAcceptanceResponse(
        terms_accepted_at=user.terms_accepted_at,
        terms_version=user.terms_version,
        privacy_accepted_at=user.privacy_accepted_at,
        privacy_version=user.privacy_version,
    )


@router.post("/legal-acceptance", response_model=LegalAcceptanceResponse)
def save_legal_acceptance(
    payload: LegalAcceptanceRequest,
    request: Request,
    identity: AuthenticatedUser = Depends(get_authenticated_user),
    _origin: None = Depends(require_trusted_origin),
    db: Session = Depends(get_db),
) -> LegalAcceptanceResponse:
    user = db.get(User, identity.user.id)
    if user is None:
        raise HTTPException(status_code=404, detail="User not found")
    now = datetime.now(timezone.utc)
    user.terms_accepted_at = now
    user.terms_version = payload.terms_version
    user.privacy_accepted_at = now
    user.privacy_version = payload.privacy_version
    record_event(
        db,
        action="user.legal_acceptance",
        resource_type="user",
        outcome="success",
        actor_user_id=user.id,
        actor_type="user",
        resource_id=user.id,
        tenant_id=getattr(user, "tenant_id", None),
        request_id=request.headers.get("x-request-id"),
    )
    db.commit()
    return LegalAcceptanceResponse(
        terms_accepted_at=user.terms_accepted_at,
        terms_version=user.terms_version,
        privacy_accepted_at=user.privacy_accepted_at,
        privacy_version=user.privacy_version,
    )
