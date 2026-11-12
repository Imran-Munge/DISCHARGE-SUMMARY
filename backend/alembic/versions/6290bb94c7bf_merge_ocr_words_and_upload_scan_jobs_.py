"""merge ocr_words and upload_scan_jobs heads

Revision ID: 6290bb94c7bf
Revises: e3f7a9c2d640, e8f9a0b1c2d3
Create Date: 2026-11-09 21:35:20.804994

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = '6290bb94c7bf'
down_revision: Union[str, Sequence[str], None] = ('e3f7a9c2d640', 'e8f9a0b1c2d3')
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Upgrade schema."""
    pass


def downgrade() -> None:
    """Downgrade schema."""
    pass
