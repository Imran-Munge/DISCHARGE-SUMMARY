"""Add finalized discharge-summary status and finalization audit columns.

Introduces a ``finalized`` status for discharge summaries and draft versions,
plus ``finalized_by_user_id`` / ``finalized_at`` columns on draft versions so
an appropriately authorized hospital user can finalize a draft and trigger PDF
generation without the action being recorded as a doctor approval.

Revision ID: i3j4k5l6m7n8
Revises: h2i3j4k5l6m7
Create Date: 2026-11-29
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision: str = "i3j4k5l6m7n8"
down_revision: Union[str, Sequence[str], None] = "h2i3j4k5l6m7"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # Discharge summary status gains the finalized state.
    op.drop_constraint("ck_discharge_summaries_status", "discharge_summaries", type_="check")
    op.create_check_constraint(
        "ck_discharge_summaries_status",
        "discharge_summaries",
        "status IN ('draft', 'in_review', 'approved', 'finalized')",
    )

    # Draft version status gains the finalized state.
    op.drop_constraint("ck_draft_versions_status", "draft_versions", type_="check")
    op.create_check_constraint(
        "ck_draft_versions_status",
        "draft_versions",
        "status IN ('draft', 'in_review', 'approved', 'superseded', 'finalized')",
    )

    # Finalization tracking on draft versions (distinct from doctor approval).
    op.add_column(
        "draft_versions",
        sa.Column(
            "finalized_by_user_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("users.id", ondelete="SET NULL"),
            nullable=True,
        ),
    )
    op.add_column(
        "draft_versions",
        sa.Column("finalized_at", sa.DateTime(timezone=True), nullable=True),
    )


def downgrade() -> None:
    op.drop_column("draft_versions", "finalized_at")
    op.drop_column("draft_versions", "finalized_by_user_id")
    op.drop_constraint("ck_draft_versions_status", "draft_versions", type_="check")
    op.create_check_constraint(
        "ck_draft_versions_status",
        "draft_versions",
        "status IN ('draft', 'in_review', 'approved', 'superseded')",
    )
    op.drop_constraint("ck_discharge_summaries_status", "discharge_summaries", type_="check")
    op.create_check_constraint(
        "ck_discharge_summaries_status",
        "discharge_summaries",
        "status IN ('draft', 'in_review', 'approved')",
    )
