"""add unique constraint on draft_versions generation_id

Revision ID: 7c9d3e2f1a4b
Revises: 069472da5dc0
Create Date: 2026-11-07 17:00:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = '7c9d3e2f1a4b'
down_revision: Union[str, Sequence[str], None] = '3ba63edd8fd5'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Add unique constraint on draft_versions.generation_id."""
    op.create_unique_constraint(
        "uq_draft_versions_generation_id",
        "draft_versions",
        ["generation_id"],
    )


def downgrade() -> None:
    """Remove unique constraint on draft_versions.generation_id."""
    op.drop_constraint(
        "uq_draft_versions_generation_id",
        "draft_versions",
        type_="unique",
    )
