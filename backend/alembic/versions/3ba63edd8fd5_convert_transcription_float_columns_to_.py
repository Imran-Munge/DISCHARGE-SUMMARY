"""convert transcription float columns to double precision

Revision ID: 3ba63edd8fd5
Revises: 069472da5dc0
Create Date: 2026-11-07 16:51:15.663289

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql


# revision identifiers, used by Alembic.
revision: str = '3ba63edd8fd5'
down_revision: Union[str, Sequence[str], None] = '069472da5dc0'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Upgrade schema."""
    op.alter_column('audio_transcriptions', 'duration_seconds',
               existing_type=sa.INTEGER(),
               type_=postgresql.DOUBLE_PRECISION(),
               existing_nullable=True)
    op.alter_column('audio_transcriptions', 'confidence',
               existing_type=sa.INTEGER(),
               type_=postgresql.DOUBLE_PRECISION(),
               existing_nullable=True)
    op.alter_column('transcription_segments', 'start_time',
               existing_type=sa.INTEGER(),
               type_=postgresql.DOUBLE_PRECISION(),
               existing_nullable=False)
    op.alter_column('transcription_segments', 'end_time',
               existing_type=sa.INTEGER(),
               type_=postgresql.DOUBLE_PRECISION(),
               existing_nullable=False)
    op.alter_column('transcription_segments', 'confidence',
               existing_type=sa.INTEGER(),
               type_=postgresql.DOUBLE_PRECISION(),
               existing_nullable=True)


def downgrade() -> None:
    """Downgrade schema."""
    op.alter_column('transcription_segments', 'confidence',
               existing_type=postgresql.DOUBLE_PRECISION(),
               type_=sa.INTEGER(),
               existing_nullable=True)
    op.alter_column('transcription_segments', 'end_time',
               existing_type=postgresql.DOUBLE_PRECISION(),
               type_=sa.INTEGER(),
               existing_nullable=False)
    op.alter_column('transcription_segments', 'start_time',
               existing_type=postgresql.DOUBLE_PRECISION(),
               type_=sa.INTEGER(),
               existing_nullable=False)
    op.alter_column('audio_transcriptions', 'confidence',
               existing_type=postgresql.DOUBLE_PRECISION(),
               type_=sa.INTEGER(),
               existing_nullable=True)
    op.alter_column('audio_transcriptions', 'duration_seconds',
               existing_type=postgresql.DOUBLE_PRECISION(),
               type_=sa.INTEGER(),
               existing_nullable=True)
