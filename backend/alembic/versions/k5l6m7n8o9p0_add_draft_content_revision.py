"""Add optimistic concurrency revision to draft versions.

Revision ID: k5l6m7n8o9p0
Revises: j4k5l6m7n8o9
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

revision: str = "k5l6m7n8o9p0"
down_revision: Union[str, Sequence[str], None] = "j4k5l6m7n8o9"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "draft_versions",
        sa.Column("content_revision", sa.Integer(), nullable=False, server_default="1"),
    )


def downgrade() -> None:
    op.drop_column("draft_versions", "content_revision")
