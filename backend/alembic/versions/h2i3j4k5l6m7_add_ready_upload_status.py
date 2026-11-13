"""add explicit ready state for uploads when malware scanning is disabled

Revision ID: h2i3j4k5l6m7
Revises: g1h2i3j4k5l6
Create Date: 2026-11-13
"""
from typing import Sequence, Union

from alembic import op


revision: str = "h2i3j4k5l6m7"
down_revision: Union[str, Sequence[str], None] = "g1h2i3j4k5l6"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.drop_constraint("ck_upload_objects_status", "upload_objects", type_="check")
    op.create_check_constraint(
        "ck_upload_objects_status",
        "upload_objects",
        "status IN ('pending_upload', 'ready', 'quarantined', 'clean', 'rejected')",
    )


def downgrade() -> None:
    op.execute("UPDATE upload_objects SET status = 'quarantined' WHERE status = 'ready'")
    op.drop_constraint("ck_upload_objects_status", "upload_objects", type_="check")
    op.create_check_constraint(
        "ck_upload_objects_status",
        "upload_objects",
        "status IN ('pending_upload', 'quarantined', 'clean', 'rejected')",
    )
