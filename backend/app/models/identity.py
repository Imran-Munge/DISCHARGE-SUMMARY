from __future__ import annotations

from datetime import datetime
from typing import Any
from uuid import UUID, uuid4

from sqlalchemy import (
    CheckConstraint,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    Integer,
    JSON,
    DateTime,
    String,
    Text,
    UniqueConstraint,
    Uuid,
    event,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import DOUBLE_PRECISION, JSONB
from sqlalchemy.ext.mutable import MutableDict, MutableList
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db.base import Base, Timestamped, UUIDPrimaryKey

# MutableDict tracks changes to the top-level object. Nested dictionaries/lists
# are not tracked recursively: reassign the top-level value after nested edits,
# or add a recursive mutable type if nested in-place edits become necessary.
JSONValue = MutableDict.as_mutable(JSON().with_variant(JSONB, "postgresql"))
JSONList = MutableList.as_mutable(JSON().with_variant(JSONB, "postgresql"))


class Tenant(UUIDPrimaryKey, Timestamped, Base):
    __tablename__ = "tenants"
    __table_args__ = (
        CheckConstraint("status IN ('pending', 'active', 'suspended')", name="ck_tenants_status"),
        Index("ix_tenants_status", "status"),
    )

    name: Mapped[str] = mapped_column(String(200), nullable=False)
    status: Mapped[str] = mapped_column(String(20), nullable=False, default="pending", server_default="pending")
    timezone: Mapped[str] = mapped_column(String(64), nullable=False, default="Asia/Kolkata", server_default="Asia/Kolkata")
    retention_policy: Mapped[dict[str, Any]] = mapped_column(JSONValue, nullable=False, default=dict, server_default="{}")

    hospital_profile: Mapped[HospitalProfile | None] = relationship(back_populates="tenant", cascade="all, delete-orphan", uselist=False)
    memberships: Mapped[list[TenantMembership]] = relationship(back_populates="tenant", cascade="all, delete-orphan")


class HospitalProfile(Timestamped, Base):
    __tablename__ = "hospital_profiles"

    # Shared primary/foreign key makes each profile belong to exactly one tenant.
    tenant_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), ForeignKey("tenants.id", ondelete="CASCADE"), primary_key=True)
    address: Mapped[str | None] = mapped_column(String(1000))
    contact_phone: Mapped[str | None] = mapped_column(String(32))
    contact_email: Mapped[str | None] = mapped_column(String(320))
    logo_storage_key: Mapped[str | None] = mapped_column(String(1024))
    settings: Mapped[dict[str, Any]] = mapped_column(JSONValue, nullable=False, default=dict, server_default="{}")

    tenant: Mapped[Tenant] = relationship(back_populates="hospital_profile")


class User(UUIDPrimaryKey, Timestamped, Base):
    __tablename__ = "users"
    __table_args__ = (
        CheckConstraint("status IN ('invited', 'active', 'disabled')", name="ck_users_status"),
        Index("ix_users_status", "status"),
        Index("uq_users_email_normalized", text("lower(email)"), unique=True),
    )

    email: Mapped[str | None] = mapped_column(String(320))
    username: Mapped[str | None] = mapped_column(String(48), unique=True, index=True)
    email_verified: Mapped[bool] = mapped_column(default=False, nullable=False, server_default="false")
    email_verification_hash: Mapped[str | None] = mapped_column(String(64))
    email_verification_expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    email_verification_attempts: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default="0")
    phone: Mapped[str | None] = mapped_column(String(32), unique=True)
    password_hash: Mapped[str | None] = mapped_column(String(255))
    # Deprecated compatibility field. ExternalIdentity is the supported mapping.
    auth_provider_id: Mapped[str | None] = mapped_column(String(255), unique=True)
    status: Mapped[str] = mapped_column(String(20), nullable=False, default="invited", server_default="invited")
    terms_accepted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    terms_version: Mapped[str | None] = mapped_column(String(64), nullable=True)
    privacy_accepted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    privacy_version: Mapped[str | None] = mapped_column(String(64), nullable=True)

    memberships: Mapped[list[TenantMembership]] = relationship(back_populates="user", cascade="all, delete-orphan")
    external_identities: Mapped[list[ExternalIdentity]] = relationship(back_populates="user", cascade="all, delete-orphan")


class TenantMembership(UUIDPrimaryKey, Timestamped, Base):
    __tablename__ = "tenant_memberships"
    __table_args__ = (
        UniqueConstraint("tenant_id", "user_id", name="uq_tenant_memberships_tenant_user"),
        CheckConstraint(
            "role IN ('hospital_admin', 'medical_staff', 'doctor')",
            name="ck_tenant_memberships_role",
        ),
        CheckConstraint(
            "status IN ('invited', 'active', 'suspended')",
            name="ck_tenant_memberships_status",
        ),
        Index("ix_tenant_memberships_tenant_role", "tenant_id", "role"),
        Index("ix_tenant_memberships_user", "user_id"),
        Index("ix_tenant_memberships_status", "status"),
    )

    tenant_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), ForeignKey("tenants.id", ondelete="CASCADE"), nullable=False)
    user_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE"), nullable=False)
    role: Mapped[str] = mapped_column(String(32), nullable=False)
    status: Mapped[str] = mapped_column(String(20), nullable=False, default="invited", server_default="invited")
    permissions: Mapped[dict[str, Any]] = mapped_column(JSONValue, nullable=False, default=dict, server_default="{}")

    tenant: Mapped[Tenant] = relationship(back_populates="memberships")
    user: Mapped[User] = relationship(back_populates="memberships")


class ExternalIdentity(UUIDPrimaryKey, Timestamped, Base):
    __tablename__ = "external_identities"
    __table_args__ = (
        CheckConstraint("provider IN ('google', 'apple', 'sms')", name="ck_external_identities_provider"),
        UniqueConstraint("provider", "provider_subject", name="uq_external_identities_provider_subject"),
        UniqueConstraint("user_id", "provider", name="uq_external_identities_user_provider"),
        Index("ix_external_identities_user", "user_id"),
    )

    user_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE"), nullable=False)
    provider: Mapped[str] = mapped_column(String(16), nullable=False)
    provider_subject: Mapped[str] = mapped_column(String(255), nullable=False)

    user: Mapped[User] = relationship(back_populates="external_identities")


class PlatformAdmin(Base):
    __tablename__ = "platform_admins"

    user_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE"), primary_key=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())
    granted_by_user_id: Mapped[UUID | None] = mapped_column(Uuid(as_uuid=True), ForeignKey("users.id", ondelete="SET NULL"))
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    user: Mapped[User] = relationship(foreign_keys=[user_id])


class AuthSession(UUIDPrimaryKey, Base):
    __tablename__ = "auth_sessions"
    __table_args__ = (
        Index("ix_auth_sessions_user_expires", "user_id", "expires_at"),
    )

    user_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE"), nullable=False)
    token_hash: Mapped[str] = mapped_column(String(64), nullable=False, unique=True)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())

    user: Mapped[User] = relationship()


class AuthChallenge(UUIDPrimaryKey, Base):
    __tablename__ = "auth_challenges"
    __table_args__ = (
        CheckConstraint("provider IN ('google', 'apple')", name="ck_auth_challenges_provider"),
        Index("ix_auth_challenges_expires", "expires_at"),
    )

    provider: Mapped[str] = mapped_column(String(16), nullable=False)
    nonce_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    state_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    consumed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())


class OtpChallenge(UUIDPrimaryKey, Base):
    __tablename__ = "otp_challenges"
    __table_args__ = (
        CheckConstraint("attempt_count >= 0 AND attempt_count <= 5", name="ck_otp_challenges_attempt_count"),
        CheckConstraint("purpose IN ('login', 'phone_password_reset')", name="ck_otp_challenges_purpose"),
        Index("ix_otp_challenges_phone_created", "phone", "created_at"),
        Index("ix_otp_challenges_expires", "expires_at"),
    )

    phone: Mapped[str] = mapped_column(String(32), nullable=False)
    purpose: Mapped[str] = mapped_column(String(24), nullable=False, default="login", server_default="login")
    otp_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    resend_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    attempt_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    consumed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())


class PasswordResetToken(Base):
    __tablename__ = "password_reset_tokens"
    __table_args__ = (
        Index("ix_password_reset_tokens_user_expires", "user_id", "expires_at"),
        Index("ix_password_reset_tokens_expires", "expires_at"),
    )

    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid4)
    user_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE"), nullable=False)
    token_hash: Mapped[str] = mapped_column(String(64), nullable=False, unique=True)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    consumed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())
class SmsSendCounter(Base):
    __tablename__ = "sms_send_counters"
    __table_args__ = (
        CheckConstraint(
            "scope IN ('phone', 'ip', 'login_username', 'login_ip')",
            name="ck_sms_send_counters_scope",
        ),
        Index("ix_sms_send_counters_expires", "window_expires_at"),
    )

    scope: Mapped[str] = mapped_column(String(16), primary_key=True)
    scope_key: Mapped[str] = mapped_column(String(64), primary_key=True)
    window_started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), primary_key=True)
    window_expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    send_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)


class TenantInvitation(UUIDPrimaryKey, Timestamped, Base):
    __tablename__ = "tenant_invitations"
    __table_args__ = (
        CheckConstraint("role IN ('hospital_admin', 'medical_staff', 'doctor')", name="ck_tenant_invitations_role"),
        Index("ix_tenant_invitations_tenant_email", "tenant_id", "email"),
        Index("ix_tenant_invitations_expires", "expires_at"),
    )

    tenant_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), ForeignKey("tenants.id", ondelete="CASCADE"), nullable=False)
    email: Mapped[str] = mapped_column(String(320), nullable=False)
    phone: Mapped[str | None] = mapped_column(String(32))
    role: Mapped[str] = mapped_column(String(32), nullable=False)
    token_hash: Mapped[str] = mapped_column(String(64), nullable=False, unique=True)
    setup_pin_hash: Mapped[str | None] = mapped_column(String(64))
    setup_pin_expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    setup_pin_attempt_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default="0")
    setup_pin_consumed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    invited_by_user_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), ForeignKey("users.id", ondelete="RESTRICT"), nullable=False)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    accepted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    accepted_by_user_id: Mapped[UUID | None] = mapped_column(Uuid(as_uuid=True), ForeignKey("users.id", ondelete="SET NULL"))


class UploadObject(UUIDPrimaryKey, Timestamped, Base):
    __tablename__ = "upload_objects"
    __table_args__ = (
        CheckConstraint("status IN ('pending_upload', 'ready', 'quarantined', 'clean', 'rejected', 'policy_exempt')", name="ck_upload_objects_status"),
        CheckConstraint("expected_bytes > 0", name="ck_upload_objects_expected_bytes"),
        Index("ix_upload_objects_tenant_created", "tenant_id", "created_at"),
        Index("ix_upload_objects_encounter", "encounter_id"),
        Index("ix_upload_objects_status", "status"),
        UniqueConstraint("tenant_id", "id", name="uq_upload_objects_tenant_id_id"),
    )

    tenant_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), ForeignKey("tenants.id", ondelete="CASCADE"), nullable=False)
    encounter_id: Mapped[UUID | None] = mapped_column(Uuid(as_uuid=True), ForeignKey("encounters.id", ondelete="SET NULL"))
    uploaded_by_user_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), ForeignKey("users.id", ondelete="RESTRICT"), nullable=False)
    original_filename: Mapped[str | None] = mapped_column(String(255))
    storage_key: Mapped[str] = mapped_column(String(1024), nullable=False, unique=True)
    content_type: Mapped[str] = mapped_column(String(128), nullable=False)
    expected_bytes: Mapped[int] = mapped_column(Integer, nullable=False)
    checksum_sha256: Mapped[str] = mapped_column(String(44), nullable=False)
    status: Mapped[str] = mapped_column(String(24), nullable=False, default="pending_upload", server_default="pending_upload")


class UploadScanJob(UUIDPrimaryKey, Timestamped, Base):
    """Durable outbox job for scanning one quarantined upload."""

    __tablename__ = "upload_scan_jobs"
    __table_args__ = (
        CheckConstraint(
            "status IN ('queued', 'running', 'clean', 'rejected', 'failed')",
            name="ck_upload_scan_jobs_status",
        ),
        CheckConstraint("attempt_count >= 0", name="ck_upload_scan_jobs_attempt_count"),
        CheckConstraint("max_attempts > 0", name="ck_upload_scan_jobs_max_attempts"),
        UniqueConstraint("upload_id", name="uq_upload_scan_jobs_upload_id"),
        Index("ix_upload_scan_jobs_due", "status", "next_attempt_at", "created_at"),
        Index("ix_upload_scan_jobs_tenant", "tenant_id", "created_at"),
        ForeignKeyConstraint(
            ["tenant_id", "upload_id"], ["upload_objects.tenant_id", "upload_objects.id"],
            name="fk_upload_scan_jobs_upload_tenant", ondelete="CASCADE",
        ),
    )

    tenant_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    upload_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="queued", server_default="queued")
    attempt_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default="0")
    max_attempts: Mapped[int] = mapped_column(Integer, nullable=False, default=8, server_default="8")
    next_attempt_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())
    locked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    lease_token: Mapped[UUID | None] = mapped_column(Uuid(as_uuid=True))
    last_error_code: Mapped[str | None] = mapped_column(String(64))
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class AuditEvent(Base):
    __tablename__ = "audit_events"
    __table_args__ = (
        CheckConstraint("actor_type IN ('user', 'platform_admin', 'system', 'anonymous')", name="ck_audit_events_actor_type"),
        CheckConstraint("outcome IN ('success', 'denied', 'failure')", name="ck_audit_events_outcome"),
        Index("ix_audit_events_tenant_created", "tenant_id", "created_at"),
        Index("ix_audit_events_actor_created", "actor_user_id", "created_at"),
        Index("ix_audit_events_action_created", "action", "created_at"),
    )

    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid4)
    # Historical identifiers intentionally have no FKs so retained audit rows stay immutable.
    tenant_id: Mapped[UUID | None] = mapped_column(Uuid(as_uuid=True))
    actor_user_id: Mapped[UUID | None] = mapped_column(Uuid(as_uuid=True))
    actor_type: Mapped[str] = mapped_column(String(24), nullable=False)
    action: Mapped[str] = mapped_column(String(96), nullable=False)
    resource_type: Mapped[str] = mapped_column(String(64), nullable=False)
    resource_id: Mapped[UUID | None] = mapped_column(Uuid(as_uuid=True))
    outcome: Mapped[str] = mapped_column(String(16), nullable=False)
    reason_code: Mapped[str | None] = mapped_column(String(64))
    previous_status: Mapped[str | None] = mapped_column(String(20))
    new_status: Mapped[str | None] = mapped_column(String(20))
    request_id: Mapped[str | None] = mapped_column(String(64))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())


@event.listens_for(AuditEvent, "before_update")
def _prevent_audit_event_update(_mapper: Any, _connection: Any, _target: AuditEvent) -> None:
    raise ValueError("Audit events are append-only")


@event.listens_for(AuditEvent, "before_delete")
def _prevent_audit_event_delete(_mapper: Any, _connection: Any, _target: AuditEvent) -> None:
    raise ValueError("Audit events are append-only")


class Patient(UUIDPrimaryKey, Timestamped, Base):
    __tablename__ = "patients"
    __table_args__ = (
        Index("ix_patients_owner_created", "owner_user_id", "created_at"),
        Index("ix_patients_tenant", "tenant_id"),
        UniqueConstraint("tenant_id", "id", name="uq_patients_tenant_id"),
    )

    tenant_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), ForeignKey("tenants.id", ondelete="CASCADE"), nullable=False)
    owner_user_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE"), nullable=False)
    patient_code: Mapped[str] = mapped_column(String(32), nullable=False, unique=True)
    name: Mapped[str] = mapped_column(String(200), nullable=False)
    phone: Mapped[str] = mapped_column(String(32), nullable=False)
    email: Mapped[str | None] = mapped_column(String(320))
    # Keep the existing nullable database column while storing the private object key.
    photo_asset_id: Mapped[str | None] = mapped_column("photo_storage_key", String(1024))
    archived_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class Encounter(UUIDPrimaryKey, Timestamped, Base):
    __tablename__ = "encounters"
    __table_args__ = (
        CheckConstraint("status IN ('draft', 'in_progress', 'completed', 'cancelled')", name="ck_encounters_status"),
        UniqueConstraint("tenant_id", "id", name="uq_encounters_tenant_id"),
        UniqueConstraint("tenant_id", "encounter_number", name="uq_encounters_tenant_number"),
        UniqueConstraint("tenant_id", "patient_id", "id", name="uq_encounters_tenant_patient_id"),
        ForeignKeyConstraint(
            ["tenant_id", "patient_id"],
            ["patients.tenant_id", "patients.id"],
            name="fk_encounters_patient_tenant",
            ondelete="CASCADE",
        ),
        Index("ix_encounters_tenant_patient_created", "tenant_id", "patient_id", "created_at"),
        Index("ix_encounters_created_by", "created_by_user_id"),
    )

    tenant_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), ForeignKey("tenants.id", ondelete="CASCADE"), nullable=False)
    patient_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    encounter_number: Mapped[str] = mapped_column(String(32), nullable=False)
    admission_date: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    discharge_date: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    department: Mapped[str | None] = mapped_column(String(160))
    ward: Mapped[str | None] = mapped_column(String(160))
    bed_number: Mapped[str | None] = mapped_column(String(32))
    attending_doctor_id: Mapped[UUID | None] = mapped_column(Uuid(as_uuid=True), ForeignKey("users.id", ondelete="SET NULL"))
    discharge_type: Mapped[str | None] = mapped_column(String(32))
    discharge_condition: Mapped[str | None] = mapped_column(String(160))
    status: Mapped[str] = mapped_column(String(20), nullable=False, default="draft", server_default="draft")
    created_by_user_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), ForeignKey("users.id", ondelete="RESTRICT"), nullable=False)
    summary: Mapped["DischargeSummary | None"] = relationship(back_populates="encounter", cascade="all, delete-orphan", uselist=False)

class DischargeSummary(UUIDPrimaryKey, Timestamped, Base):
    __tablename__ = "discharge_summaries"
    __table_args__ = (
        CheckConstraint("template_type IN ('standard', 'medicine', 'surgical', 'obstetrics')", name="ck_discharge_summaries_template"),
        CheckConstraint("status IN ('draft', 'in_review', 'approved', 'finalized')", name="ck_discharge_summaries_status"),
        UniqueConstraint("encounter_id", name="uq_discharge_summaries_encounter"),
        UniqueConstraint("tenant_id", "id", name="uq_discharge_summaries_tenant_id"),
        Index("ix_discharge_summaries_tenant_patient", "tenant_id", "patient_id"),
        Index("ix_discharge_summaries_updated", "tenant_id", "updated_at"),
        ForeignKeyConstraint(
            ["tenant_id", "patient_id"],
            ["patients.tenant_id", "patients.id"],
            name="fk_discharge_summaries_patient_tenant",
            ondelete="CASCADE",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "patient_id", "encounter_id"],
            ["encounters.tenant_id", "encounters.patient_id", "encounters.id"],
            name="fk_discharge_summaries_encounter_relationship",
            ondelete="CASCADE",
        ),
    )

    tenant_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), ForeignKey("tenants.id", ondelete="CASCADE"), nullable=False)
    patient_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    encounter_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    template_type: Mapped[str] = mapped_column(String(32), nullable=False, default="standard", server_default="standard")
    clinical_notes: Mapped[str | None] = mapped_column(Text)
    status: Mapped[str] = mapped_column(String(20), nullable=False, default="draft", server_default="draft")
    created_by_user_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), ForeignKey("users.id", ondelete="RESTRICT"), nullable=False)
    updated_by_user_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), ForeignKey("users.id", ondelete="RESTRICT"), nullable=False)
    encounter: Mapped[Encounter] = relationship(back_populates="summary")


# ---------------------------------------------------------------------------
# Document extraction and OCR
# ---------------------------------------------------------------------------


class DocumentExtraction(UUIDPrimaryKey, Timestamped, Base):
    """Result of extracting text from a single uploaded document."""

    __tablename__ = "document_extractions"
    __table_args__ = (
        CheckConstraint(
            "status IN ('success', 'empty', 'corrupted', 'unsupported', 'error')",
            name="ck_document_extractions_status",
        ),
        Index("ix_document_extractions_upload", "upload_id"),
        Index("ix_document_extractions_tenant_created", "tenant_id", "created_at"),
        ForeignKeyConstraint(
            ["upload_id"],
            ["upload_objects.id"],
            name="fk_document_extractions_upload_tenant",
            ondelete="CASCADE",
        ),
    )

    tenant_id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("tenants.id", ondelete="CASCADE"), nullable=False
    )
    upload_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    filename: Mapped[str] = mapped_column(String(255), nullable=False)
    content_type: Mapped[str] = mapped_column(String(128), nullable=False)
    status: Mapped[str] = mapped_column(String(24), nullable=False)
    page_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default="0")
    full_text: Mapped[str | None] = mapped_column(Text)
    warnings: Mapped[list[str] | None] = mapped_column(JSONList, nullable=True)
    errors: Mapped[list[str] | None] = mapped_column(JSONList, nullable=True)
    ocr_applied_pages: Mapped[list[int] | None] = mapped_column(JSONList, nullable=True)

    pages: Mapped[list["ExtractionPage"]] = relationship(
        back_populates="extraction", cascade="all, delete-orphan"
    )


class ExtractionPage(UUIDPrimaryKey, Timestamped, Base):
    """Single page-level extraction result within a document extraction."""

    __tablename__ = "extraction_pages"
    __table_args__ = (
        ForeignKeyConstraint(
            ["extraction_id"],
            ["document_extractions.id"],
            name="fk_extraction_pages_extraction",
            ondelete="CASCADE",
        ),
        Index("ix_extraction_pages_extraction_page", "extraction_id", "page_number"),
    )

    extraction_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    page_number: Mapped[int] = mapped_column(Integer, nullable=False)
    text: Mapped[str] = mapped_column(Text, default="", server_default="")
    source_reference: Mapped[str] = mapped_column(String(255), nullable=False)
    ocr_applied: Mapped[bool] = mapped_column(default=False, nullable=False, server_default="false")
    ocr_words: Mapped[list[dict] | None] = mapped_column(JSONList, nullable=True)

    extraction: Mapped[DocumentExtraction] = relationship(back_populates="pages")


# ---------------------------------------------------------------------------
# Audio transcription
# ---------------------------------------------------------------------------


class AudioTranscription(UUIDPrimaryKey, Timestamped, Base):
    """Result of transcribing a single uploaded audio file."""

    __tablename__ = "audio_transcriptions"
    __table_args__ = (
        CheckConstraint(
            "status IN ('success', 'empty', 'unsupported', 'error', 'timeout')",
            name="ck_audio_transcriptions_status",
        ),
        Index("ix_audio_transcriptions_upload", "upload_id"),
        Index("ix_audio_transcriptions_tenant_created", "tenant_id", "created_at"),
        ForeignKeyConstraint(
            ["upload_id"],
            ["upload_objects.id"],
            name="fk_audio_transcriptions_upload_tenant",
            ondelete="CASCADE",
        ),
    )

    tenant_id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("tenants.id", ondelete="CASCADE"), nullable=False
    )
    upload_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    filename: Mapped[str] = mapped_column(String(255), nullable=False)
    content_type: Mapped[str] = mapped_column(String(128), nullable=False)
    status: Mapped[str] = mapped_column(String(24), nullable=False)
    text: Mapped[str] = mapped_column(Text, default="", server_default="")
    language: Mapped[str | None] = mapped_column(String(16))
    duration_seconds: Mapped[float | None] = mapped_column(DOUBLE_PRECISION())
    confidence: Mapped[float | None] = mapped_column(DOUBLE_PRECISION())
    provider: Mapped[str] = mapped_column(String(64), nullable=False)
    model: Mapped[str | None] = mapped_column(String(128))
    warnings: Mapped[list[str] | None] = mapped_column(JSONList, nullable=True)
    errors: Mapped[list[str] | None] = mapped_column(JSONList, nullable=True)

    segments: Mapped[list["TranscriptionSegment"]] = relationship(
        back_populates="transcription", cascade="all, delete-orphan"
    )


class TranscriptionSegment(UUIDPrimaryKey, Timestamped, Base):
    """Single timestamped segment within an audio transcription."""

    __tablename__ = "transcription_segments"
    __table_args__ = (
        ForeignKeyConstraint(
            ["transcription_id"],
            ["audio_transcriptions.id"],
            name="fk_transcription_segments_transcription",
            ondelete="CASCADE",
        ),
        Index("ix_transcription_segments_transcription_start", "transcription_id", "start_time"),
    )

    transcription_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    start_time: Mapped[float] = mapped_column(DOUBLE_PRECISION(), nullable=False)
    end_time: Mapped[float] = mapped_column(DOUBLE_PRECISION(), nullable=False)
    text: Mapped[str] = mapped_column(Text, nullable=False)
    confidence: Mapped[float | None] = mapped_column(DOUBLE_PRECISION())

    transcription: Mapped[AudioTranscription] = relationship(back_populates="segments")


# ---------------------------------------------------------------------------
# Clinical normalization
# ---------------------------------------------------------------------------


class NormalizationRun(UUIDPrimaryKey, Timestamped, Base):
    """Result of normalizing clinical information from an encounter context."""

    __tablename__ = "normalization_runs"
    __table_args__ = (
        CheckConstraint(
            "status IN ('success', 'partial', 'empty', 'error')",
            name="ck_normalization_runs_status",
        ),
        Index("ix_normalization_runs_encounter", "encounter_id"),
        Index("ix_normalization_runs_tenant_created", "tenant_id", "created_at"),
        Index("ix_normalization_runs_execution", "execution_id"),
        ForeignKeyConstraint(
            ["tenant_id", "encounter_id"],
            ["encounters.tenant_id", "encounters.id"],
            name="fk_normalization_runs_encounter_tenant",
            ondelete="CASCADE",
        ),
    )

    tenant_id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("tenants.id", ondelete="CASCADE"), nullable=False
    )
    encounter_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    status: Mapped[str] = mapped_column(String(24), nullable=False)
    normalized_data: Mapped[dict[str, Any] | None] = mapped_column(JSONValue, nullable=True)
    missing_fields: Mapped[list[str] | None] = mapped_column(JSONList, nullable=True)
    conflicting_fields: Mapped[list[str] | None] = mapped_column(JSONList, nullable=True)
    source_references: Mapped[list[str] | None] = mapped_column(JSONList, nullable=True)
    warnings: Mapped[list[str] | None] = mapped_column(JSONList, nullable=True)
    errors: Mapped[list[str] | None] = mapped_column(JSONList, nullable=True)
    provider: Mapped[str] = mapped_column(String(64), nullable=False)
    model: Mapped[str | None] = mapped_column(String(128))
    execution_id: Mapped[UUID | None] = mapped_column(
        Uuid(as_uuid=True), nullable=True
    )


# ---------------------------------------------------------------------------
# Discharge-summary generation
# ---------------------------------------------------------------------------


class GenerationRun(UUIDPrimaryKey, Timestamped, Base):
    """Result of generating a structured discharge-summary draft."""

    __tablename__ = "generation_runs"
    __table_args__ = (
        CheckConstraint(
            "status IN ('success', 'partial', 'empty', 'error')",
            name="ck_generation_runs_status",
        ),
        Index("ix_generation_runs_encounter", "encounter_id"),
        Index("ix_generation_runs_tenant_created", "tenant_id", "created_at"),
        Index("ix_generation_runs_execution", "execution_id"),
        ForeignKeyConstraint(
            ["tenant_id", "encounter_id"],
            ["encounters.tenant_id", "encounters.id"],
            name="fk_generation_runs_encounter_tenant",
            ondelete="CASCADE",
        ),
    )

    tenant_id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("tenants.id", ondelete="CASCADE"), nullable=False
    )
    encounter_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    status: Mapped[str] = mapped_column(String(24), nullable=False)
    draft_sections: Mapped[dict[str, Any] | None] = mapped_column(JSONValue, nullable=True)
    global_warnings: Mapped[list[str] | None] = mapped_column(JSONList, nullable=True)
    input_artifact_ids: Mapped[list[UUID] | None] = mapped_column(JSONList, nullable=True)
    provider: Mapped[str] = mapped_column(String(64), nullable=False)
    model: Mapped[str | None] = mapped_column(String(128))
    execution_id: Mapped[UUID | None] = mapped_column(
        Uuid(as_uuid=True), nullable=True
    )

    sections: Mapped[list["DraftSection"]] = relationship(
        back_populates="generation", cascade="all, delete-orphan"
    )
    versions: Mapped[list["DraftVersion"]] = relationship(
        back_populates="generation", cascade="all, delete-orphan"
    )


class DraftSection(UUIDPrimaryKey, Timestamped, Base):
    """Single structured section within a generation run."""

    __tablename__ = "draft_sections"
    __table_args__ = (
        ForeignKeyConstraint(
            ["generation_id"],
            ["generation_runs.id"],
            name="fk_draft_sections_generation",
            ondelete="CASCADE",
        ),
        Index("ix_draft_sections_generation_section", "generation_id", "section_key"),
    )

    generation_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    section_key: Mapped[str] = mapped_column(String(64), nullable=False)
    text: Mapped[str] = mapped_column(Text, default="", server_default="")
    source_references: Mapped[list[str]] = mapped_column(JSONList, nullable=False, default=list, server_default="[]")
    missing_information: Mapped[list[str]] = mapped_column(JSONList, nullable=False, default=list, server_default="[]")
    conflicts: Mapped[list[str]] = mapped_column(JSONList, nullable=False, default=list, server_default="[]")

    generation: Mapped[GenerationRun] = relationship(back_populates="sections")


class DraftVersion(UUIDPrimaryKey, Timestamped, Base):
    """Versioned discharge-summary snapshot with optimistic edit concurrency."""

    __tablename__ = "draft_versions"
    __table_args__ = (
        CheckConstraint(
            "status IN ('draft', 'in_review', 'approved', 'superseded', 'finalized')",
            name="ck_draft_versions_status",
        ),
        Index("ix_draft_versions_generation", "generation_id"),
        Index("ix_draft_versions_encounter_status", "encounter_id", "status"),
        UniqueConstraint(
            "generation_id", name="uq_draft_versions_generation_id"
        ),
        UniqueConstraint(
            "encounter_id", "version_number",
            name="uq_draft_versions_encounter_version",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "encounter_id"],
            ["encounters.tenant_id", "encounters.id"],
            name="fk_draft_versions_encounter_tenant",
            ondelete="CASCADE",
        ),
        ForeignKeyConstraint(
            ["generation_id"],
            ["generation_runs.id"],
            name="fk_draft_versions_generation",
            ondelete="CASCADE",
        ),
    )

    tenant_id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("tenants.id", ondelete="CASCADE"), nullable=False
    )
    encounter_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    generation_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    version_number: Mapped[int] = mapped_column(Integer, nullable=False, default=1, server_default="1")
    content_revision: Mapped[int] = mapped_column(Integer, nullable=False, default=1, server_default="1")
    status: Mapped[str] = mapped_column(String(20), nullable=False, default="draft", server_default="draft")
    content: Mapped[dict[str, Any]] = mapped_column(JSONValue, nullable=False, default=dict, server_default="{}")
    source_references: Mapped[list[str]] = mapped_column(JSONList, nullable=False, default=list, server_default="[]")
    approved_by_user_id: Mapped[UUID | None] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    approved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    finalized_by_user_id: Mapped[UUID | None] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    finalized_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    review_comments: Mapped[str | None] = mapped_column(Text)

    generation: Mapped[GenerationRun] = relationship(back_populates="versions")


# ---------------------------------------------------------------------------
# Clinical validation
# ---------------------------------------------------------------------------


class ValidationResult(UUIDPrimaryKey, Timestamped, Base):
    """Result of validating a discharge-summary draft before clinician review."""

    __tablename__ = "validation_results"
    __table_args__ = (
        CheckConstraint(
            "status IN ('valid', 'info_only', 'warnings', 'errors', 'critical')",
            name="ck_validation_results_status",
        ),
        Index("ix_validation_results_encounter", "encounter_id"),
        Index("ix_validation_results_tenant_created", "tenant_id", "created_at"),
        ForeignKeyConstraint(
            ["tenant_id", "encounter_id"],
            ["encounters.tenant_id", "encounters.id"],
            name="fk_validation_results_encounter_tenant",
            ondelete="CASCADE",
        ),
    )

    tenant_id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("tenants.id", ondelete="CASCADE"), nullable=False
    )
    encounter_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    generation_run_id: Mapped[UUID | None] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("generation_runs.id", ondelete="SET NULL"), nullable=True
    )
    status: Mapped[str] = mapped_column(String(24), nullable=False)
    can_proceed_to_review: Mapped[bool] = mapped_column(default=False, nullable=False, server_default="false")
    summary: Mapped[str | None] = mapped_column(Text)
    issues: Mapped[list[dict[str, Any]] | None] = mapped_column(JSONList, nullable=True)

    issues_detail: Mapped[list["ValidationIssue"]] = relationship(
        back_populates="validation_result", cascade="all, delete-orphan"
    )


class ValidationIssue(UUIDPrimaryKey, Timestamped, Base):
    """Single validation issue found during draft validation."""

    __tablename__ = "validation_issues"
    __table_args__ = (
        CheckConstraint(
            "severity IN ('info', 'warning', 'error', 'critical')",
            name="ck_validation_issues_severity",
        ),
        ForeignKeyConstraint(
            ["validation_result_id"],
            ["validation_results.id"],
            name="fk_validation_issues_result",
            ondelete="CASCADE",
        ),
        Index("ix_validation_issues_result_severity", "validation_result_id", "severity"),
    )

    validation_result_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    severity: Mapped[str] = mapped_column(String(16), nullable=False)
    field: Mapped[str] = mapped_column(String(128), nullable=False)
    description: Mapped[str] = mapped_column(Text, nullable=False)
    source_references: Mapped[list[str]] = mapped_column(JSONList, nullable=False, default=list, server_default="[]")
    section: Mapped[str | None] = mapped_column(String(64))

    validation_result: Mapped[ValidationResult] = relationship(back_populates="issues_detail")


# ---------------------------------------------------------------------------
# Doctor review and approval
# ---------------------------------------------------------------------------


class DoctorReview(UUIDPrimaryKey, Timestamped, Base):
    """Record of a doctor's review and approval/rejection decision."""

    __tablename__ = "doctor_reviews"
    __table_args__ = (
        CheckConstraint(
            "decision IN ('approved', 'rejected', 'requested_changes')",
            name="ck_doctor_reviews_decision",
        ),
        Index("ix_doctor_reviews_encounter", "encounter_id"),
        Index("ix_doctor_reviews_reviewer", "reviewer_user_id"),
        Index("ix_doctor_reviews_decision", "decision"),
        ForeignKeyConstraint(
            ["tenant_id", "encounter_id"],
            ["encounters.tenant_id", "encounters.id"],
            name="fk_doctor_reviews_encounter_tenant",
            ondelete="CASCADE",
        ),
    )

    tenant_id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("tenants.id", ondelete="CASCADE"), nullable=False
    )
    encounter_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    draft_version_id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("draft_versions.id", ondelete="RESTRICT"), nullable=False
    )
    reviewer_user_id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("users.id", ondelete="RESTRICT"), nullable=False
    )
    decision: Mapped[str] = mapped_column(String(24), nullable=False)
    comments: Mapped[str | None] = mapped_column(Text)
    reviewed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())

    draft_version: Mapped[DraftVersion] = relationship()


# ---------------------------------------------------------------------------
# Generated PDFs
# ---------------------------------------------------------------------------


class GeneratedPDF(UUIDPrimaryKey, Timestamped, Base):
    """Generated PDF for an approved discharge summary draft version."""

    __tablename__ = "generated_pdfs"
    __table_args__ = (
        CheckConstraint(
            "status IN ('pending', 'completed', 'failed')",
            name="ck_generated_pdfs_status",
        ),
        Index("ix_generated_pdfs_encounter", "encounter_id"),
        Index("ix_generated_pdfs_status", "status"),
        ForeignKeyConstraint(
            ["tenant_id", "encounter_id"],
            ["encounters.tenant_id", "encounters.id"],
            name="fk_generated_pdfs_encounter_tenant",
            ondelete="CASCADE",
        ),
        ForeignKeyConstraint(
            ["draft_version_id"],
            ["draft_versions.id"],
            name="fk_generated_pdfs_draft_version",
            ondelete="RESTRICT",
        ),
    )

    tenant_id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("tenants.id", ondelete="CASCADE"), nullable=False
    )
    encounter_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    draft_version_id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True), nullable=False
    )
    storage_key: Mapped[str] = mapped_column(String(512), nullable=False)
    status: Mapped[str] = mapped_column(
        String(20), nullable=False, default="pending", server_default="pending"
    )
    generation_date: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True)
    )
    download_count: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default="0"
    )
    failure_reason: Mapped[str | None] = mapped_column(Text)
    generation_attempts: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default="0"
    )

    draft_version: Mapped[DraftVersion] = relationship()


# ---------------------------------------------------------------------------
# Processing operations
# ---------------------------------------------------------------------------


class ProcessingJob(UUIDPrimaryKey, Timestamped, Base):
    """Generic tracker for background processing jobs (extraction, OCR, transcription, etc.)."""

    __tablename__ = "processing_jobs"
    __table_args__ = (
        CheckConstraint(
            "status IN ('queued', 'running', 'completed', 'failed', 'cancelled')",
            name="ck_processing_jobs_status",
        ),
        CheckConstraint("retry_count >= 0", name="ck_processing_jobs_retry_count"),
        Index("ix_processing_jobs_status_created", "status", "created_at"),
        Index("ix_processing_jobs_type_status", "job_type", "status"),
        Index("ix_processing_jobs_tenant", "tenant_id"),
        Index("ix_processing_jobs_execution", "execution_id"),
        ForeignKeyConstraint(
            ["tenant_id"],
            ["tenants.id"],
            name="fk_processing_jobs_tenant",
            ondelete="CASCADE",
        ),
    )

    tenant_id: Mapped[UUID | None] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("tenants.id", ondelete="CASCADE"), nullable=True
    )
    encounter_id: Mapped[UUID | None] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("encounters.id", ondelete="CASCADE"), nullable=True
    )
    job_type: Mapped[str] = mapped_column(String(64), nullable=False)
    status: Mapped[str] = mapped_column(String(24), nullable=False, default="queued", server_default="queued")
    retry_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default="0")
    max_retries: Mapped[int] = mapped_column(Integer, nullable=False, default=3, server_default="3")
    failure_details: Mapped[str | None] = mapped_column(Text)
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    execution_id: Mapped[UUID | None] = mapped_column(
        Uuid(as_uuid=True), nullable=True
    )



# ---------------------------------------------------------------------------
# Patient batch foundation
# ---------------------------------------------------------------------------


class PatientBatch(UUIDPrimaryKey, Timestamped, Base):
    """Tenant-scoped grouping of up to five independent patient encounters."""

    __tablename__ = "patient_batches"
    __table_args__ = (
        CheckConstraint(
            "status IN ('created', 'queued', 'processing', 'completed', 'partially_failed', 'failed', 'cancelled')",
            name="ck_patient_batches_status",
        ),
        UniqueConstraint("tenant_id", "id", name="uq_patient_batches_tenant_id"),
        Index("ix_patient_batches_tenant_created", "tenant_id", "created_at"),
    )

    tenant_id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("tenants.id", ondelete="CASCADE"), nullable=False
    )
    created_by_user_id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("users.id", ondelete="RESTRICT"), nullable=False
    )
    status: Mapped[str] = mapped_column(
        String(24), nullable=False, default="created", server_default="created"
    )

    items: Mapped[list["PatientBatchItem"]] = relationship(
        back_populates="batch",
        cascade="all, delete-orphan",
        order_by="PatientBatchItem.created_at",
    )


class PatientBatchItem(UUIDPrimaryKey, Timestamped, Base):
    """One patient's independent encounter association inside a batch."""

    __tablename__ = "patient_batch_items"
    __table_args__ = (
        CheckConstraint(
            "status IN ('selected', 'queued', 'processing', 'completed', 'failed', 'cancelled')",
            name="ck_patient_batch_items_status",
        ),
        CheckConstraint("attempt_count >= 0", name="ck_patient_batch_items_attempt_count"),
        CheckConstraint("max_attempts > 0", name="ck_patient_batch_items_max_attempts"),
        UniqueConstraint(
            "batch_id", "patient_id", name="uq_patient_batch_items_batch_patient"
        ),
        UniqueConstraint(
            "processing_job_id", name="uq_patient_batch_items_processing_job"
        ),
        UniqueConstraint(
            "batch_id", "encounter_id", name="uq_patient_batch_items_batch_encounter"
        ),
        ForeignKeyConstraint(
            ["tenant_id", "batch_id"],
            ["patient_batches.tenant_id", "patient_batches.id"],
            name="fk_patient_batch_items_batch_tenant",
            ondelete="CASCADE",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "patient_id"],
            ["patients.tenant_id", "patients.id"],
            name="fk_patient_batch_items_patient_tenant",
            ondelete="CASCADE",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "patient_id", "encounter_id"],
            ["encounters.tenant_id", "encounters.patient_id", "encounters.id"],
            name="fk_patient_batch_items_encounter_tenant_patient",
            ondelete="CASCADE",
        ),
        ForeignKeyConstraint(
            ["processing_job_id"],
            ["processing_jobs.id"],
            name="fk_patient_batch_items_processing_job",
            ondelete="SET NULL",
        ),
        Index("ix_patient_batch_items_batch_created", "batch_id", "created_at"),
        Index("ix_patient_batch_items_tenant_encounter", "tenant_id", "encounter_id"),
        Index(
            "ix_patient_batch_items_queue",
            "status",
            "next_attempt_at",
            "created_at",
        ),
    )

    tenant_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    batch_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    patient_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    encounter_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    encounter_created: Mapped[bool] = mapped_column(
        nullable=False, default=False, server_default="false"
    )
    status: Mapped[str] = mapped_column(
        String(24), nullable=False, default="selected", server_default="selected"
    )
    processing_job_id: Mapped[UUID | None] = mapped_column(Uuid(as_uuid=True))
    attempt_count: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default="0"
    )
    max_attempts: Mapped[int] = mapped_column(
        Integer, nullable=False, default=4, server_default="4"
    )
    next_attempt_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    locked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    lease_token: Mapped[UUID | None] = mapped_column(Uuid(as_uuid=True))
    last_error_code: Mapped[str | None] = mapped_column(String(64))
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    batch: Mapped[PatientBatch] = relationship(back_populates="items")
