"""add encounter_id to processing_jobs

Revision ID: 8e9f0a1b2c3d
Revises: 7c9d3e2f1a4b
Create Date: 2026-11-07 17:30:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = '8e9f0a1b2c3d'
down_revision: Union[str, Sequence[str], None] = '7c9d3e2f1a4b'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Add encounter_id column to processing_jobs."""
    op.add_column(
        'processing_jobs',
        sa.Column(
            'encounter_id',
            sa.Uuid(as_uuid=True),
            sa.ForeignKey('encounters.id', ondelete='CASCADE'),
            nullable=True,
        ),
    )
    op.create_index(
        'ix_processing_jobs_encounter',
        'processing_jobs',
        ['encounter_id'],
    )


def downgrade() -> None:
    """Remove encounter_id column from processing_jobs."""
    op.drop_index('ix_processing_jobs_encounter', table_name='processing_jobs')
    op.drop_column('processing_jobs', 'encounter_id')
