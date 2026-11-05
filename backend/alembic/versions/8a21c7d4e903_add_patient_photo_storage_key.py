"""add private patient photo reference

Revision ID: 8a21c7d4e903
Revises: c42e71a93b65
Create Date: 2026-11-05
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

revision: str = "8a21c7d4e903"
down_revision: Union[str, Sequence[str], None] = "c42e71a93b65"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column("patients", sa.Column("photo_storage_key", sa.String(length=1024), nullable=True))


def downgrade() -> None:
    op.drop_column("patients", "photo_storage_key")
