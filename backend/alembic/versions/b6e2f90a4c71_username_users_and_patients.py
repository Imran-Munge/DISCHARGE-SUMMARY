"""add username accounts and patient records

Revision ID: b6e2f90a4c71
Revises: a1c9d4e7b602
Create Date: 2026-11-05
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

revision: str = "b6e2f90a4c71"
down_revision: Union[str, Sequence[str], None] = "a1c9d4e7b602"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column("users", sa.Column("username", sa.String(length=48), nullable=True))
    op.add_column("users", sa.Column("email_verified", sa.Boolean(), server_default=sa.false(), nullable=False))
    op.add_column("users", sa.Column("email_verification_hash", sa.String(length=64), nullable=True))
    op.add_column("users", sa.Column("email_verification_expires_at", sa.DateTime(timezone=True), nullable=True))
    op.add_column("users", sa.Column("email_verification_attempts", sa.Integer(), server_default="0", nullable=False))
    op.execute("UPDATE users SET email_verified = true WHERE status = 'active' AND email IS NOT NULL")
    op.create_index("ix_users_username", "users", ["username"], unique=True)
    op.create_table(
        "patients",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("owner_user_id", sa.Uuid(), nullable=False),
        sa.Column("patient_code", sa.String(length=32), nullable=False),
        sa.Column("name", sa.String(length=200), nullable=False),
        sa.Column("phone", sa.String(length=32), nullable=False),
        sa.Column("email", sa.String(length=320), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.ForeignKeyConstraint(["tenant_id"], ["tenants.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["owner_user_id"], ["users.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("patient_code"),
    )
    op.create_index("ix_patients_owner_created", "patients", ["owner_user_id", "created_at"])
    op.create_index("ix_patients_tenant", "patients", ["tenant_id"])


def downgrade() -> None:
    op.drop_index("ix_patients_tenant", table_name="patients")
    op.drop_index("ix_patients_owner_created", table_name="patients")
    op.drop_table("patients")
    op.drop_index("ix_users_username", table_name="users")
    op.drop_column("users", "email_verification_attempts")
    op.drop_column("users", "email_verification_expires_at")
    op.drop_column("users", "email_verification_hash")
    op.drop_column("users", "email_verified")
    op.drop_column("users", "username")
