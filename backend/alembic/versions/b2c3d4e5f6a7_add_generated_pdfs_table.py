"""add generated_pdfs table

Revision ID: b2c3d4e5f6a7
Revises: a1b2c3d4e5f6
Create Date: 2026-11-07 18:00:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = 'b2c3d4e5f6a7'
down_revision: Union[str, Sequence[str], None] = 'a1b2c3d4e5f6'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Add generated_pdfs table."""
    op.create_table(
        'generated_pdfs',
        sa.Column('id', sa.Uuid(as_uuid=True), nullable=False),
        sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column('updated_at', sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column('tenant_id', sa.Uuid(as_uuid=True), nullable=False),
        sa.Column('encounter_id', sa.Uuid(as_uuid=True), nullable=False),
        sa.Column('draft_version_id', sa.Uuid(as_uuid=True), nullable=False),
        sa.Column('storage_key', sa.String(length=512), nullable=False),
        sa.Column('status', sa.String(length=20), nullable=False, server_default='pending'),
        sa.Column('generation_date', sa.DateTime(timezone=True), nullable=True),
        sa.Column('download_count', sa.Integer(), nullable=False, server_default='0'),
        sa.Column('failure_reason', sa.Text(), nullable=True),
        sa.Column('generation_attempts', sa.Integer(), nullable=False, server_default='0'),
        sa.CheckConstraint(
            "status IN ('pending', 'completed', 'failed')",
            name='ck_generated_pdfs_status',
        ),
        sa.ForeignKeyConstraint(
            ['tenant_id', 'encounter_id'],
            ['encounters.tenant_id', 'encounters.id'],
            name='fk_generated_pdfs_encounter_tenant',
            ondelete='CASCADE',
        ),
        sa.ForeignKeyConstraint(
            ['draft_version_id'],
            ['draft_versions.id'],
            name='fk_generated_pdfs_draft_version',
            ondelete='RESTRICT',
        ),
        sa.PrimaryKeyConstraint('id'),
    )
    op.create_index(
        'ix_generated_pdfs_encounter',
        'generated_pdfs',
        ['encounter_id'],
    )
    op.create_index(
        'ix_generated_pdfs_status',
        'generated_pdfs',
        ['status'],
    )


def downgrade() -> None:
    """Remove generated_pdfs table."""
    op.drop_index('ix_generated_pdfs_status', table_name='generated_pdfs')
    op.drop_index('ix_generated_pdfs_encounter', table_name='generated_pdfs')
    op.drop_table('generated_pdfs')
