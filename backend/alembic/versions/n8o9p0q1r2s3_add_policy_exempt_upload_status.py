"""Allow policy-exempt uploads in the persisted upload status constraint.

Revision ID: n8o9p0q1r2s3
Revises: m7n8o9p0q1r2
"""
from typing import Sequence, Union

from alembic import op


revision: str = "n8o9p0q1r2s3"
down_revision: Union[str, Sequence[str], None] = "m7n8o9p0q1r2"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.drop_constraint("ck_upload_objects_status", "upload_objects", type_="check")
    op.create_check_constraint(
        "ck_upload_objects_status",
        "upload_objects",
        "status IN ('pending_upload', 'ready', 'quarantined', 'clean', 'rejected', 'policy_exempt')",
    )


def downgrade() -> None:
    # Fail closed if rolling back while exempt uploads exist: quarantine them
    # so they cannot be processed without passing the normal validation path.
    op.execute(
        "UPDATE upload_objects SET status = 'quarantined' WHERE status = 'policy_exempt'"
    )
    op.drop_constraint("ck_upload_objects_status", "upload_objects", type_="check")
    op.create_check_constraint(
        "ck_upload_objects_status",
        "upload_objects",
        "status IN ('pending_upload', 'ready', 'quarantined', 'clean', 'rejected')",
    )
