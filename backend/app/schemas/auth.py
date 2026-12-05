from datetime import datetime
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, EmailStr, Field, model_validator


class ChallengeResponse(BaseModel):
    challenge_id: UUID
    nonce: str
    state: str
    expires_at: datetime


class GoogleLoginRequest(BaseModel):
    id_token: str = Field(min_length=20, max_length=8192)
    challenge_id: UUID
    state: str = Field(min_length=16, max_length=256)


class AppleLoginRequest(BaseModel):
    authorization_code: str = Field(min_length=1, max_length=4096)
    challenge_id: UUID
    state: str = Field(min_length=16, max_length=256)


class OtpSendRequest(BaseModel):
    phone: str = Field(min_length=7, max_length=32)
    purpose: Literal["login", "phone_password_reset"] = "login"


class OtpSendResponse(BaseModel):
    status: Literal["otp_sent", "accepted"] = "accepted"
    challenge_id: UUID | None = None
    retry_after_seconds: int = 0


class OtpVerifyRequest(BaseModel):
    challenge_id: UUID
    phone: str = Field(min_length=7, max_length=32)
    code: str = Field(pattern=r"^[0-9]{6}$")
    invitation_code: str | None = Field(default=None, max_length=256)


class InvitationAcceptRequest(BaseModel):
    email: EmailStr
    pin: str = Field(pattern=r"^[0-9]{6}$")
    password: str = Field(min_length=8, max_length=72)


class PasswordLoginRequest(BaseModel):
    username: str = Field(min_length=3, max_length=48)
    password: str = Field(min_length=8, max_length=72)


class PasswordResetRequest(BaseModel):
    email: EmailStr


class PasswordResetConfirmRequest(BaseModel):
    token: str = Field(min_length=32, max_length=512)
    password: str = Field(min_length=8, max_length=72)


class PhonePasswordResetVerifyRequest(BaseModel):
    challenge_id: UUID
    phone: str = Field(min_length=7, max_length=32)
    code: str = Field(pattern=r"^[0-9]{6}$")
    password: str = Field(min_length=8, max_length=72)


class MembershipSummary(BaseModel):
    tenant_id: UUID
    tenant_name: str
    role: str


class CurrentUserResponse(BaseModel):
    user_id: UUID
    email: str | None
    memberships: list[MembershipSummary]
    is_platform_admin: bool


class LoginResponse(BaseModel):
    status: Literal["authenticated", "onboarding_required"] = "authenticated"
    user: CurrentUserResponse | None = None


class TenantCreateRequest(BaseModel):
    name: str = Field(min_length=2, max_length=200)
    username: str = Field(min_length=3, max_length=48, pattern=r"^[a-zA-Z0-9_.-]+$")
    password: str = Field(min_length=10, max_length=72)
    timezone: str = Field(default="Asia/Kolkata", min_length=1, max_length=64)


class TenantCreateResponse(BaseModel):
    tenant_id: UUID
    name: str
    username: str
    status: str


class InvitationCreateRequest(BaseModel):
    email: EmailStr
    phone: str | None = Field(default=None, max_length=32)
    role: Literal["hospital_admin", "medical_staff", "doctor"]


class InvitationCreateResponse(BaseModel):
    invitation_id: UUID
    invitation_pin: str | None = None
    email_sent: bool = False
    pin_expires_at: datetime | None = None
    expires_at: datetime


class TenantResponse(BaseModel):
    id: UUID
    name: str
    status: str
    timezone: str

class TenantStatusUpdateRequest(BaseModel):
    status: Literal["active", "suspended"]


class UploadCreateRequest(BaseModel):
    content_type: Literal[
        "application/pdf",
        "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        "image/png", "image/jpeg", "image/tiff", "image/webp",
        "audio/mpeg",
        "audio/wav",
        "audio/mp4",
        "audio/webm",
        "audio/ogg",
    ]
    size_bytes: int = Field(gt=0)
    checksum_sha256: str = Field(pattern=r"^[A-Za-z0-9+/]{43}=$")
    encounter_id: UUID
    original_filename: str = Field(min_length=1, max_length=255)
    # Batch identifiers are supplied together for server-side patient/encounter
    # association validation. Existing single-encounter uploads omit both.
    batch_id: UUID | None = None
    batch_item_id: UUID | None = None

    @model_validator(mode="after")
    def validate_batch_association(self):
        if (self.batch_id is None) != (self.batch_item_id is None):
            raise ValueError("Batch ID and batch item ID must be supplied together.")
        return self


class UploadCreateResponse(BaseModel):
    upload_id: UUID


class UploadResponse(BaseModel):
    upload_id: UUID
    status: str


class EncounterUploadResponse(BaseModel):
    upload_id: UUID
    encounter_id: UUID
    original_filename: str
    content_type: str
    expected_bytes: int
    status: str
    processing_eligible: bool = False
    created_at: datetime
    scan_job_status: str | None = None
    scan_attempt_count: int | None = None
    scan_max_attempts: int | None = None
    scan_error_code: str | None = None


class AuditEventResponse(BaseModel):
    id: UUID
    actor_user_id: UUID | None
    actor_type: str
    action: str
    resource_type: str
    resource_id: UUID | None
    outcome: str
    reason_code: str | None
    previous_status: str | None = None
    new_status: str | None = None
    request_id: str | None
    created_at: datetime


class AuditEventPage(BaseModel):
    items: list[AuditEventResponse]
    limit: int
    offset: int
    has_more: bool


class AdminUserCreateRequest(BaseModel):
    tenant_id: UUID
    username: str = Field(min_length=3, max_length=48, pattern=r"^[a-zA-Z0-9_.-]+$")
    password: str = Field(min_length=10, max_length=72)
    email: EmailStr
    phone: str = Field(min_length=7, max_length=32)
    role: Literal["hospital_admin", "medical_staff", "doctor"] = "medical_staff"


class AdminUserAssignRequest(BaseModel):
    tenant_id: UUID
    role: Literal["hospital_admin", "medical_staff", "doctor"] = "medical_staff"


class AdminUserResponse(BaseModel):
    user_id: UUID
    tenant_id: UUID
    tenant_name: str
    username: str
    email: EmailStr
    phone: str
    role: str
    status: str
    email_verified: bool


class PatientCreateRequest(BaseModel):
    name: str = Field(min_length=2, max_length=200)
    phone: str = Field(min_length=7, max_length=32)
    email: EmailStr | None = None


class PatientResponse(BaseModel):
    id: UUID
    patient_code: str
    name: str
    phone: str
    email: str | None
    photo_url: str | None = None
    created_at: datetime
    archived_at: datetime | None = None


class LegalAcceptanceResponse(BaseModel):
    terms_accepted_at: datetime | None
    terms_version: str | None
    privacy_accepted_at: datetime | None
    privacy_version: str | None


class LegalAcceptanceRequest(BaseModel):
    terms_version: str = Field(min_length=1, max_length=64)
    privacy_version: str = Field(min_length=1, max_length=64)
