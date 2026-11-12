"""retain migration-chain position for encounter-version uniqueness

Revision ID: a1b2c3d4e5f6
Revises: 9f1e2a3b4c5d
Create Date: 2026-11-07 17:50:00.000000

"""
from typing import Sequence, Union

# revision identifiers, used by Alembic.
revision: str = 'a1b2c3d4e5f6'
down_revision: Union[str, Sequence[str], None] = '9f1e2a3b4c5d'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """No-op: 069472da5dc0 already creates this constraint."""


def downgrade() -> None:
    """No-op: the constraint is owned by 069472da5dc0."""
