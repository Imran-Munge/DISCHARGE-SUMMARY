"""Add partial index for processing_jobs queue polling optimization.

Revision ID: j4k5l6m7n8o9
Revises: i3j4k5l6m7n8
Create Date: 2026-12-02
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

revision: str = "j4k5l6m7n8o9"
down_revision: Union[str, Sequence[str], None] = "i3j4k5l6m7n8"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    # Partial index for the worker polling query in claim_processing_job:
    # SELECT ... WHERE status IN ('queued', 'running') AND tenant_id = ? AND encounter_id = ? AND job_type = ?
    # ORDER BY created_at DESC LIMIT 1 FOR UPDATE
    #
    # This index targets the WHERE clause used by create_processing_job (idempotency check)
    # and claim_processing_job (claim queued job by ID).
    #
    # The partial index only includes rows that are actively queued/running,
    # which is a small subset of all processing_jobs.
    op.execute("""
        CREATE INDEX IF NOT EXISTS ix_processing_jobs_active_queue
        ON processing_jobs (tenant_id, encounter_id, job_type, status, created_at DESC)
        WHERE status IN ('queued', 'running');
    """)


def downgrade() -> None:
    op.execute("DROP INDEX IF EXISTS ix_processing_jobs_active_queue")