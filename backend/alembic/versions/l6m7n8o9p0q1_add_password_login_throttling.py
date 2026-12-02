"""Allow durable password-login counters.

Revision ID: l6m7n8o9p0q1
Revises: k5l6m7n8o9p0
"""
from typing import Sequence, Union

from alembic import op


revision: str = "l6m7n8o9p0q1"
down_revision: Union[str, Sequence[str], None] = "k5l6m7n8o9p0"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.drop_constraint("ck_sms_send_counters_scope", "sms_send_counters", type_="check")
    op.create_check_constraint(
        "ck_sms_send_counters_scope",
        "sms_send_counters",
        "scope IN ('phone', 'ip', 'login_username', 'login_ip')",
    )


def downgrade() -> None:
    op.execute(
        "DELETE FROM sms_send_counters WHERE scope IN ('login_username', 'login_ip')"
    )
    op.drop_constraint("ck_sms_send_counters_scope", "sms_send_counters", type_="check")
    op.create_check_constraint(
        "ck_sms_send_counters_scope",
        "sms_send_counters",
        "scope IN ('phone', 'ip')",
    )
