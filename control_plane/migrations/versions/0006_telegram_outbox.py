"""notifications as an outbox (payload, lease, attempts) and telegram_state (getUpdates offset) — ADR-0012

Revision ID: 0006
Revises: 0005
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision: str = "0006"
down_revision: str | None = "0005"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("notifications", sa.Column("payload_json", JSONB(), nullable=True))
    op.add_column("notifications", sa.Column("approval_id", sa.String(), nullable=True))
    op.add_column(
        "notifications", sa.Column("attempts", sa.Integer(), nullable=False, server_default=sa.text("0"))
    )
    op.add_column("notifications", sa.Column("next_attempt_at", sa.DateTime(timezone=True), nullable=True))
    op.add_column("notifications", sa.Column("sent_at", sa.DateTime(timezone=True), nullable=True))
    op.add_column("notifications", sa.Column("last_error", sa.String(), nullable=True))
    op.create_index("ix_notifications_approval_id", "notifications", ["approval_id"])
    op.create_index(
        "ix_notifications_outbox",
        "notifications",
        ["channel", "status", "next_attempt_at"],
        postgresql_where=sa.text("status = 'queued'"),
    )
    op.create_table(
        "telegram_state",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("update_offset", sa.BigInteger(), nullable=False, server_default=sa.text("0")),
    )


def downgrade() -> None:
    op.drop_table("telegram_state")
    op.drop_index("ix_notifications_outbox", table_name="notifications")
    op.drop_index("ix_notifications_approval_id", table_name="notifications")
    for column in ("last_error", "sent_at", "next_attempt_at", "attempts", "approval_id", "payload_json"):
        op.drop_column("notifications", column)
