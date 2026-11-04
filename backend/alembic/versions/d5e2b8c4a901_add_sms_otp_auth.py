"""add SMS OTP authentication

Revision ID: d5e2b8c4a901
Revises: c4b692cd2fb1
Create Date: 2026-11-04

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "d5e2b8c4a901"
down_revision: Union[str, Sequence[str], None] = "c4b692cd2fb1"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column("users", sa.Column("phone", sa.String(length=32), nullable=True))
    op.create_unique_constraint("uq_users_phone", "users", ["phone"])

    op.drop_constraint("ck_external_identities_provider", "external_identities", type_="check")
    op.create_check_constraint(
        "ck_external_identities_provider",
        "external_identities",
        "provider IN ('google', 'apple', 'sms')",
    )

    op.add_column("tenant_invitations", sa.Column("phone", sa.String(length=32), nullable=True))

    op.create_table(
        "otp_challenges",
        sa.Column("phone", sa.String(length=32), nullable=False),
        sa.Column("otp_hash", sa.String(length=64), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("resend_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("attempt_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("consumed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("now()")),
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.CheckConstraint("attempt_count >= 0 AND attempt_count <= 5", name="ck_otp_challenges_attempt_count"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_otp_challenges_phone_created", "otp_challenges", ["phone", "created_at"])
    op.create_index("ix_otp_challenges_expires", "otp_challenges", ["expires_at"])

    op.create_table(
        "sms_send_counters",
        sa.Column("scope", sa.String(length=16), nullable=False),
        sa.Column("scope_key", sa.String(length=64), nullable=False),
        sa.Column("window_started_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("window_expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("send_count", sa.Integer(), nullable=False, server_default="0"),
        sa.CheckConstraint("scope IN ('phone', 'ip')", name="ck_sms_send_counters_scope"),
        sa.PrimaryKeyConstraint("scope", "scope_key", "window_started_at"),
    )
    op.create_index("ix_sms_send_counters_expires", "sms_send_counters", ["window_expires_at"])


def downgrade() -> None:
    op.drop_index("ix_sms_send_counters_expires", table_name="sms_send_counters")
    op.drop_table("sms_send_counters")
    op.drop_index("ix_otp_challenges_expires", table_name="otp_challenges")
    op.drop_index("ix_otp_challenges_phone_created", table_name="otp_challenges")
    op.drop_table("otp_challenges")
    op.drop_column("tenant_invitations", "phone")
    op.drop_constraint("ck_external_identities_provider", "external_identities", type_="check")
    op.create_check_constraint(
        "ck_external_identities_provider",
        "external_identities",
        "provider IN ('google', 'apple')",
    )
    op.drop_constraint("uq_users_phone", "users", type_="unique")
    op.drop_column("users", "phone")
