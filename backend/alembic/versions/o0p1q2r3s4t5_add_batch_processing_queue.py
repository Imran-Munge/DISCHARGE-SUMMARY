"""Add durable per-patient batch processing queue metadata.

Revision ID: o0p1q2r3s4t5
Revises: n8o9p0q1r2s3
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "o0p1q2r3s4t5"
down_revision: Union[str, Sequence[str], None] = "n8o9p0q1r2s3"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("patient_batch_items", sa.Column("processing_job_id", sa.Uuid(), nullable=True))
    op.add_column(
        "patient_batch_items",
        sa.Column("attempt_count", sa.Integer(), server_default="0", nullable=False),
    )
    op.add_column(
        "patient_batch_items",
        sa.Column("max_attempts", sa.Integer(), server_default="4", nullable=False),
    )
    op.add_column(
        "patient_batch_items",
        sa.Column("next_attempt_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
    )
    op.add_column("patient_batch_items", sa.Column("locked_at", sa.DateTime(timezone=True), nullable=True))
    op.add_column("patient_batch_items", sa.Column("lease_token", sa.Uuid(), nullable=True))
    op.add_column("patient_batch_items", sa.Column("last_error_code", sa.String(length=64), nullable=True))
    op.add_column("patient_batch_items", sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True))
    op.create_foreign_key(
        "fk_patient_batch_items_processing_job",
        "patient_batch_items",
        "processing_jobs",
        ["processing_job_id"],
        ["id"],
        ondelete="SET NULL",
    )
    op.create_check_constraint(
        "ck_patient_batch_items_attempt_count",
        "patient_batch_items",
        "attempt_count >= 0",
    )
    op.create_check_constraint(
        "ck_patient_batch_items_max_attempts",
        "patient_batch_items",
        "max_attempts > 0",
    )
    op.create_unique_constraint(
        "uq_patient_batch_items_processing_job",
        "patient_batch_items",
        ["processing_job_id"],
    )
    op.create_index(
        "ix_patient_batch_items_queue",
        "patient_batch_items",
        ["status", "next_attempt_at", "created_at"],
    )


def downgrade() -> None:
    op.drop_index("ix_patient_batch_items_queue", table_name="patient_batch_items")
    op.drop_constraint("uq_patient_batch_items_processing_job", "patient_batch_items", type_="unique")
    op.drop_constraint("ck_patient_batch_items_max_attempts", "patient_batch_items", type_="check")
    op.drop_constraint("ck_patient_batch_items_attempt_count", "patient_batch_items", type_="check")
    op.drop_constraint(
        "fk_patient_batch_items_processing_job",
        "patient_batch_items",
        type_="foreignkey",
    )
    for column in (
        "finished_at",
        "last_error_code",
        "lease_token",
        "locked_at",
        "next_attempt_at",
        "max_attempts",
        "attempt_count",
        "processing_job_id",
    ):
        op.drop_column("patient_batch_items", column)
