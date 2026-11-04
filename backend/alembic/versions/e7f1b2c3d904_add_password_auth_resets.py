"""add password authentication and resets

Revision ID: e7f1b2c3d904
Revises: d5e2b8c4a901
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "e7f1b2c3d904"
down_revision: Union[str, Sequence[str], None] = "d5e2b8c4a901"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column("users", sa.Column("password_hash", sa.String(length=255), nullable=True))
    op.add_column(
        "otp_challenges",
        sa.Column("purpose", sa.String(length=24), nullable=False, server_default="login"),
    )
    op.create_check_constraint(
        "ck_otp_challenges_purpose",
        "otp_challenges",
        "purpose IN ('login', 'phone_password_reset')",
    )
    op.create_table(
        "password_reset_tokens",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("token_hash", sa.String(length=64), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("consumed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("now()")),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("token_hash"),
    )
    op.create_index("ix_password_reset_tokens_user_expires", "password_reset_tokens", ["user_id", "expires_at"])
    op.create_index("ix_password_reset_tokens_expires", "password_reset_tokens", ["expires_at"])


def downgrade() -> None:
    op.drop_index("ix_password_reset_tokens_expires", table_name="password_reset_tokens")
    op.drop_index("ix_password_reset_tokens_user_expires", table_name="password_reset_tokens")
    op.drop_table("password_reset_tokens")
    op.drop_constraint("ck_otp_challenges_purpose", "otp_challenges", type_="check")
    op.drop_column("otp_challenges", "purpose")
    op.drop_column("users", "password_hash")
