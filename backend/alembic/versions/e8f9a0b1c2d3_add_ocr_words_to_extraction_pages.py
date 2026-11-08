"""Add ocr_words column to extraction_pages for OCR word-level evidence persistence.

Revision ID: e8f9a0b1c2d3
Revises: d4cc05de9bae
Create Date: 2026-11-08
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision: str = "e8f9a0b1c2d3"
down_revision: Union[str, Sequence[str], None] = "d4cc05de9bae"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    # Add ocr_words JSONB column to extraction_pages.
    # Nullable: pages without OCR words (native text extraction) have NULL.
    # Existing rows are preserved; the column defaults to NULL.
    op.add_column(
        "extraction_pages",
        sa.Column(
            "ocr_words",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=True,
        ),
    )
    op.create_index(
        "ix_extraction_pages_ocr_words",
        "extraction_pages",
        ["ocr_words"],
        postgresql_using="gin",
    )


def downgrade() -> None:
    op.drop_index("ix_extraction_pages_ocr_words", table_name="extraction_pages")
    op.drop_column("extraction_pages", "ocr_words")
