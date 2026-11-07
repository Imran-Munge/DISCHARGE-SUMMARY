"""add partial unique index on processing_jobs active jobs

Revision ID: 9f1e2a3b4c5d
Revises: 8e9f0a1b2c3d
Create Date: 2026-11-07 17:45:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = '9f1e2a3b4c5d'
down_revision: Union[str, Sequence[str], None] = '8e9f0a1b2c3d'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Add partial unique index preventing duplicate active jobs."""
    op.execute(
        """
        CREATE UNIQUE INDEX ix_processing_jobs_active_unique
        ON processing_jobs (tenant_id, encounter_id, job_type)
        WHERE status IN ('queued', 'running')
        """
    )


def downgrade() -> None:
    """Remove partial unique index."""
    op.execute(
        """
        DROP INDEX IF EXISTS ix_processing_jobs_active_unique
        """
    )
