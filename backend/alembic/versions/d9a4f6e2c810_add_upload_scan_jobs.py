"""add durable malware scan jobs for quarantined uploads

Revision ID: d9a4f6e2c810
Revises: c7d8e9f0a1b2
Create Date: 2026-11-08
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "d9a4f6e2c810"
down_revision: Union[str, Sequence[str], None] = "c7d8e9f0a1b2"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "upload_scan_jobs",
        sa.Column("id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("tenant_id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("upload_id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("status", sa.String(length=16), nullable=False, server_default="queued"),
        sa.Column("attempt_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("max_attempts", sa.Integer(), nullable=False, server_default="8"),
        sa.Column("next_attempt_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("locked_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("lease_token", sa.Uuid(as_uuid=True), nullable=True),
        sa.Column("last_error_code", sa.String(length=64), nullable=True),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint(
            "status IN ('queued', 'running', 'clean', 'rejected', 'failed')",
            name="ck_upload_scan_jobs_status",
        ),
        sa.CheckConstraint("attempt_count >= 0", name="ck_upload_scan_jobs_attempt_count"),
        sa.CheckConstraint("max_attempts > 0", name="ck_upload_scan_jobs_max_attempts"),
        sa.UniqueConstraint("upload_id", name="uq_upload_scan_jobs_upload_id"),
        sa.ForeignKeyConstraint(
            ["tenant_id"], ["tenants.id"],
            name="fk_upload_scan_jobs_tenant", ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["upload_id"], ["upload_objects.id"],
            name="fk_upload_scan_jobs_upload", ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "ix_upload_scan_jobs_due",
        "upload_scan_jobs",
        ["status", "next_attempt_at", "created_at"],
    )
    op.create_index("ix_upload_scan_jobs_tenant", "upload_scan_jobs", ["tenant_id", "created_at"])


def downgrade() -> None:
    op.drop_index("ix_upload_scan_jobs_tenant", table_name="upload_scan_jobs")
    op.drop_index("ix_upload_scan_jobs_due", table_name="upload_scan_jobs")
    op.drop_table("upload_scan_jobs")
