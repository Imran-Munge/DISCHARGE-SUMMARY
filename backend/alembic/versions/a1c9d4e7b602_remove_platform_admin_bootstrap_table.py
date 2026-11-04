"""remove legacy platform admin bootstrap table

Revision ID: a1c9d4e7b602
Revises: f2a8c6d1b903
Create Date: 2026-11-04
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

revision: str = "a1c9d4e7b602"
down_revision: Union[str, Sequence[str], None] = "f2a8c6d1b903"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    # IF EXISTS also handles deployments that applied an earlier draft of the PIN migration.
    op.execute("DROP TABLE IF EXISTS platform_admin_bootstrap")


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
