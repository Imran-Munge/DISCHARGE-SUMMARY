"""record previous and new status in audit events

Revision ID: 71f4a9c2d630
Revises: b6e2f90a4c71
Create Date: 2026-11-05
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "71f4a9c2d630"
down_revision: Union[str, Sequence[str], None] = "b6e2f90a4c71"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column("audit_events", sa.Column("previous_status", sa.String(length=20), nullable=True))
    op.add_column("audit_events", sa.Column("new_status", sa.String(length=20), nullable=True))


def downgrade() -> None:
    op.drop_column("audit_events", "new_status")
    op.drop_column("audit_events", "previous_status")
