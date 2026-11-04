"""add email invitation setup PINs

Revision ID: f2a8c6d1b903
Revises: e7f1b2c3d904
Create Date: 2026-11-04
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

revision: str = "f2a8c6d1b903"
down_revision: Union[str, Sequence[str], None] = "e7f1b2c3d904"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column("tenant_invitations", sa.Column("setup_pin_hash", sa.String(length=64), nullable=True))
    op.add_column("tenant_invitations", sa.Column("setup_pin_expires_at", sa.DateTime(timezone=True), nullable=True))
    op.add_column("tenant_invitations", sa.Column("setup_pin_attempt_count", sa.Integer(), nullable=False, server_default="0"))
    op.add_column("tenant_invitations", sa.Column("setup_pin_consumed_at", sa.DateTime(timezone=True), nullable=True))
    op.create_check_constraint(
        "ck_tenant_invitations_setup_pin_attempt_count",
        "tenant_invitations",
        "setup_pin_attempt_count >= 0 AND setup_pin_attempt_count <= 5",
    )
    # The configured owner email replaces the old one-time bootstrap claim.
    op.drop_table("platform_admin_bootstrap")


def downgrade() -> None:
    op.create_table(
        "platform_admin_bootstrap",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.CheckConstraint("id = 1", name="ck_platform_admin_bootstrap_singleton"),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="RESTRICT"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("user_id"),
    )
    op.drop_constraint("ck_tenant_invitations_setup_pin_attempt_count", "tenant_invitations", type_="check")
    op.drop_column("tenant_invitations", "setup_pin_consumed_at")
    op.drop_column("tenant_invitations", "setup_pin_attempt_count")
    op.drop_column("tenant_invitations", "setup_pin_expires_at")
    op.drop_column("tenant_invitations", "setup_pin_hash")
