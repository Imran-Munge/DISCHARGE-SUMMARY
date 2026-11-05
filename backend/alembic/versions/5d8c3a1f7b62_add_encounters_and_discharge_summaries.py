"""add encounters and discharge summaries

Revision ID: 5d8c3a1f7b62
Revises: 71f4a9c2d630
Create Date: 2026-11-05
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "5d8c3a1f7b62"
down_revision: Union[str, Sequence[str], None] = "71f4a9c2d630"
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_unique_constraint("uq_patients_tenant_id", "patients", ["tenant_id", "id"])
    op.create_table(
        "encounters",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("patient_id", sa.Uuid(), nullable=False),
        sa.Column("encounter_number", sa.String(length=32), nullable=False),
        sa.Column("admission_date", sa.DateTime(timezone=True), nullable=True),
        sa.Column("discharge_date", sa.DateTime(timezone=True), nullable=True),
        sa.Column("department", sa.String(length=160), nullable=True),
        sa.Column("ward", sa.String(length=160), nullable=True),
        sa.Column("bed_number", sa.String(length=32), nullable=True),
        sa.Column("attending_doctor_id", sa.Uuid(), nullable=True),
        sa.Column("discharge_type", sa.String(length=32), nullable=True),
        sa.Column("discharge_condition", sa.String(length=160), nullable=True),
        sa.Column("status", sa.String(length=20), nullable=False, server_default="draft"),
        sa.Column("created_by_user_id", sa.Uuid(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("now()")),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("now()")),
        sa.ForeignKeyConstraint(["tenant_id"], ["tenants.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["tenant_id", "patient_id"], ["patients.tenant_id", "patients.id"], ondelete="CASCADE", name="fk_encounters_patient_tenant"),
        sa.ForeignKeyConstraint(["attending_doctor_id"], ["users.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["created_by_user_id"], ["users.id"], ondelete="RESTRICT"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("tenant_id", "id", name="uq_encounters_tenant_id"),
        sa.UniqueConstraint("tenant_id", "encounter_number", name="uq_encounters_tenant_number"),
        sa.UniqueConstraint("tenant_id", "patient_id", "id", name="uq_encounters_tenant_patient_id"),
        sa.CheckConstraint("status IN ('draft', 'in_progress', 'completed', 'cancelled')", name="ck_encounters_status"),
    )
    op.create_index("ix_encounters_tenant_patient_created", "encounters", ["tenant_id", "patient_id", "created_at"])
    op.create_index("ix_encounters_created_by", "encounters", ["created_by_user_id"])

    op.create_table(
        "discharge_summaries",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("patient_id", sa.Uuid(), nullable=False),
        sa.Column("encounter_id", sa.Uuid(), nullable=False),
        sa.Column("template_type", sa.String(length=32), nullable=False, server_default="standard"),
        sa.Column("clinical_notes", sa.Text(), nullable=True),
        sa.Column("status", sa.String(length=20), nullable=False, server_default="draft"),
        sa.Column("created_by_user_id", sa.Uuid(), nullable=False),
        sa.Column("updated_by_user_id", sa.Uuid(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("now()")),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("now()")),
        sa.ForeignKeyConstraint(["tenant_id"], ["tenants.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["tenant_id", "patient_id"], ["patients.tenant_id", "patients.id"], ondelete="CASCADE", name="fk_discharge_summaries_patient_tenant"),
        sa.ForeignKeyConstraint(["tenant_id", "patient_id", "encounter_id"], ["encounters.tenant_id", "encounters.patient_id", "encounters.id"], ondelete="CASCADE", name="fk_discharge_summaries_encounter_relationship"),
        sa.ForeignKeyConstraint(["created_by_user_id"], ["users.id"], ondelete="RESTRICT"),
        sa.ForeignKeyConstraint(["updated_by_user_id"], ["users.id"], ondelete="RESTRICT"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("encounter_id", name="uq_discharge_summaries_encounter"),
        sa.UniqueConstraint("tenant_id", "id", name="uq_discharge_summaries_tenant_id"),
        sa.CheckConstraint("template_type IN ('standard', 'medicine', 'surgical', 'obstetrics')", name="ck_discharge_summaries_template"),
        sa.CheckConstraint("status IN ('draft', 'in_review', 'approved')", name="ck_discharge_summaries_status"),
    )
    op.create_index("ix_discharge_summaries_tenant_patient", "discharge_summaries", ["tenant_id", "patient_id"])
    op.create_index("ix_discharge_summaries_updated", "discharge_summaries", ["tenant_id", "updated_at"])


def downgrade() -> None:
    op.drop_index("ix_discharge_summaries_updated", table_name="discharge_summaries")
    op.drop_index("ix_discharge_summaries_tenant_patient", table_name="discharge_summaries")
    op.drop_table("discharge_summaries")
    op.drop_index("ix_encounters_created_by", table_name="encounters")
    op.drop_index("ix_encounters_tenant_patient_created", table_name="encounters")
    op.drop_table("encounters")
    op.drop_constraint("uq_patients_tenant_id", "patients", type_="unique")
