"""add unique constraint on draft_versions encounter_id version_number

Revision ID: a1b2c3d4e5f6
Revises: 9f1e2a3b4c5d
Create Date: 2026-11-07 17:50:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = 'a1b2c3d4e5f6'
down_revision: Union[str, Sequence[str], None] = '9f1e2a3b4c5d'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Add unique constraint preventing duplicate version numbers per encounter."""
    op.create_unique_constraint(
        "uq_draft_versions_encounter_version",
        "draft_versions",
        ["encounter_id", "version_number"],
    )


def downgrade() -> None:
    """Remove unique constraint."""
    op.drop_constraint(
        "uq_draft_versions_encounter_version",
        "draft_versions",
        type_="unique",
    )
