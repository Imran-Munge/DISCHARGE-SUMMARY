from __future__ import annotations

from typing import Any
from uuid import UUID

from sqlalchemy import (
    CheckConstraint,
    ForeignKey,
    Index,
    JSON,
    String,
    UniqueConstraint,
    Uuid,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.ext.mutable import MutableDict
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db.base import Base, Timestamped, UUIDPrimaryKey

# MutableDict tracks changes to the top-level object. Nested dictionaries/lists
# are not tracked recursively: reassign the top-level value after nested edits,
# or add a recursive mutable type if nested in-place edits become necessary.
JSONValue = MutableDict.as_mutable(JSON().with_variant(JSONB, "postgresql"))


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

    email: Mapped[str] = mapped_column(String(320), nullable=False)
    auth_provider_id: Mapped[str] = mapped_column(String(255), nullable=False, unique=True)
    status: Mapped[str] = mapped_column(String(20), nullable=False, default="invited", server_default="invited")

    memberships: Mapped[list[TenantMembership]] = relationship(back_populates="user", cascade="all, delete-orphan")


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
