"""US-16 Human-Not-Present repeat purchases: repeat_orders; runs.mode and runs.repeat_id

Revision ID: 0011
Revises: 0010
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision: str = "0011"
down_revision: str | None = "0010"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

TS = sa.DateTime(timezone=True)


def upgrade() -> None:
    op.add_column("runs", sa.Column("mode", sa.String(), nullable=False, server_default="hp"))
    op.add_column("runs", sa.Column("repeat_id", sa.String(), nullable=True))
    op.create_index("ix_runs_repeat_id", "runs", ["repeat_id"])
    op.create_table(
        "repeat_orders",
        sa.Column("id", sa.String(), primary_key=True),
        sa.Column("request_text", sa.String(), nullable=False),
        sa.Column("lang", sa.String(), nullable=False, server_default="ka"),
        sa.Column("weekdays", JSONB, nullable=False),
        sa.Column("at_time", sa.String(), nullable=False),
        sa.Column("max_total_minor", sa.BigInteger(), nullable=False),
        sa.Column("active", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column("next_run_at", TS, nullable=True),
        sa.Column("last_run_id", sa.String(), nullable=True),
        sa.Column("last_run_at", TS, nullable=True),
        sa.Column("created_at", TS, nullable=False, server_default=sa.text("now()")),
        sa.Column("updated_at", TS, nullable=False, server_default=sa.text("now()")),
        sa.CheckConstraint("max_total_minor > 0", name="ck_repeat_max_positive"),
    )
    op.create_index("ix_repeat_orders_next_run_at", "repeat_orders", ["next_run_at"])


def downgrade() -> None:
    op.drop_table("repeat_orders")
    op.drop_index("ix_runs_repeat_id", "runs")
    op.drop_column("runs", "repeat_id")
    op.drop_column("runs", "mode")
