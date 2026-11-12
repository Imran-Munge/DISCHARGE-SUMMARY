"""link private uploads to encounters

Revision ID: c42e71a93b65
Revises: 5d8c3a1f7b62
Create Date: 2026-11-05
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "c42e71a93b65"
down_revision: Union[str, Sequence[str], None] = "5d8c3a1f7b62"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column("upload_objects", sa.Column("encounter_id", sa.Uuid(), nullable=True))
    op.add_column("upload_objects", sa.Column("original_filename", sa.String(length=255), nullable=True))
    op.create_foreign_key(
        "fk_upload_objects_encounter_id_encounters",
        "upload_objects",
        "encounters",
        ["encounter_id"],
        ["id"],
        ondelete="SET NULL",
    )
    op.create_index("ix_upload_objects_encounter", "upload_objects", ["encounter_id"])


def downgrade() -> None:
    op.drop_index("ix_upload_objects_encounter", table_name="upload_objects")
    op.drop_constraint("fk_upload_objects_encounter_id_encounters", "upload_objects", type_="foreignkey")
    op.drop_column("upload_objects", "original_filename")
    op.drop_column("upload_objects", "encounter_id")
