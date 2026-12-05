"""Add tenant-scoped patient batches and per-patient encounter items.

Revision ID: m7n8o9p0q1r2
Revises: l6m7n8o9p0q1
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "m7n8o9p0q1r2"
down_revision: Union[str, Sequence[str], None] = "l6m7n8o9p0q1"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "patient_batches",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("created_by_user_id", sa.Uuid(), nullable=False),
        sa.Column("status", sa.String(length=24), server_default="created", nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.CheckConstraint(
            "status IN ('created', 'queued', 'processing', 'completed', 'partially_failed', 'failed', 'cancelled')",
            name="ck_patient_batches_status",
        ),
        sa.ForeignKeyConstraint(["tenant_id"], ["tenants.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["created_by_user_id"], ["users.id"], ondelete="RESTRICT"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("tenant_id", "id", name="uq_patient_batches_tenant_id"),
    )
    op.create_index(
        "ix_patient_batches_tenant_created",
        "patient_batches",
        ["tenant_id", "created_at"],
    )

    op.create_table(
        "patient_batch_items",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("batch_id", sa.Uuid(), nullable=False),
        sa.Column("patient_id", sa.Uuid(), nullable=False),
        sa.Column("encounter_id", sa.Uuid(), nullable=False),
        sa.Column("encounter_created", sa.Boolean(), server_default=sa.text("false"), nullable=False),
        sa.Column("status", sa.String(length=24), server_default="selected", nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.CheckConstraint(
            "status IN ('selected', 'queued', 'processing', 'completed', 'failed', 'cancelled')",
            name="ck_patient_batch_items_status",
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id", "batch_id"],
            ["patient_batches.tenant_id", "patient_batches.id"],
            name="fk_patient_batch_items_batch_tenant",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id", "patient_id"],
            ["patients.tenant_id", "patients.id"],
            name="fk_patient_batch_items_patient_tenant",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id", "patient_id", "encounter_id"],
            ["encounters.tenant_id", "encounters.patient_id", "encounters.id"],
            name="fk_patient_batch_items_encounter_tenant_patient",
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "batch_id", "patient_id", name="uq_patient_batch_items_batch_patient"
        ),
        sa.UniqueConstraint(
            "batch_id", "encounter_id", name="uq_patient_batch_items_batch_encounter"
        ),
    )
    op.create_index(
        "ix_patient_batch_items_batch_created",
        "patient_batch_items",
        ["batch_id", "created_at"],
    )
    op.create_index(
        "ix_patient_batch_items_tenant_encounter",
        "patient_batch_items",
        ["tenant_id", "encounter_id"],
    )

    # Defense-in-depth: batch and item rows are visible only inside their
    # owning tenant (or to the explicitly authorized platform-admin context).
    op.execute("ALTER TABLE patient_batches ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE patient_batch_items ENABLE ROW LEVEL SECURITY")
    op.execute("""
        CREATE POLICY patient_batches_tenant_isolation ON patient_batches
        FOR ALL
        USING (
            current_setting('myapp.is_platform_admin', true) = 'true'
            OR current_setting('myapp.tenant_id', true)::uuid = tenant_id
        )
        WITH CHECK (
            current_setting('myapp.is_platform_admin', true) = 'true'
            OR current_setting('myapp.tenant_id', true)::uuid = tenant_id
        )
    """)
    op.execute("""
        CREATE POLICY patient_batch_items_tenant_isolation ON patient_batch_items
        FOR ALL
        USING (
            current_setting('myapp.is_platform_admin', true) = 'true'
            OR current_setting('myapp.tenant_id', true)::uuid = tenant_id
        )
        WITH CHECK (
            current_setting('myapp.is_platform_admin', true) = 'true'
            OR current_setting('myapp.tenant_id', true)::uuid = tenant_id
        )
    """)


def downgrade() -> None:
    op.execute("DROP POLICY IF EXISTS patient_batch_items_tenant_isolation ON patient_batch_items")
    op.execute("DROP POLICY IF EXISTS patient_batches_tenant_isolation ON patient_batches")
    op.drop_index("ix_patient_batch_items_tenant_encounter", table_name="patient_batch_items")
    op.drop_index("ix_patient_batch_items_batch_created", table_name="patient_batch_items")
    op.drop_table("patient_batch_items")
    op.drop_index("ix_patient_batches_tenant_created", table_name="patient_batches")
    op.drop_table("patient_batches")
