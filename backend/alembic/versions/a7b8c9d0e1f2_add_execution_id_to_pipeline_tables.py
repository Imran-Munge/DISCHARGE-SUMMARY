"""Add execution_id to processing_jobs, normalization_runs, generation_runs

Revision ID: a7b8c9d0e1f2
Revises: 6290bb94c7bf
Create Date: 2026-11-12 07:15:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

# revision identifiers, used by Alembic.
revision: str = 'a7b8c9d0e1f2'
down_revision: Union[str, Sequence[str], None] = '6290bb94c7bf'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Upgrade schema."""
    op.add_column(
        'processing_jobs',
        sa.Column('execution_id', postgresql.UUID(as_uuid=True), nullable=True),
    )
    op.create_index(
        'ix_processing_jobs_execution',
        'processing_jobs',
        ['execution_id'],
    )

    op.add_column(
        'normalization_runs',
        sa.Column('execution_id', postgresql.UUID(as_uuid=True), nullable=True),
    )
    op.create_index(
        'ix_normalization_runs_execution',
        'normalization_runs',
        ['execution_id'],
    )

    op.add_column(
        'generation_runs',
        sa.Column('execution_id', postgresql.UUID(as_uuid=True), nullable=True),
    )
    op.create_index(
        'ix_generation_runs_execution',
        'generation_runs',
        ['execution_id'],
    )


def downgrade() -> None:
    """Downgrade schema."""
    op.drop_index('ix_generation_runs_execution', table_name='generation_runs')
    op.drop_column('generation_runs', 'execution_id')

    op.drop_index('ix_normalization_runs_execution', table_name='normalization_runs')
    op.drop_column('normalization_runs', 'execution_id')

    op.drop_index('ix_processing_jobs_execution', table_name='processing_jobs')
    op.drop_column('processing_jobs', 'execution_id')
