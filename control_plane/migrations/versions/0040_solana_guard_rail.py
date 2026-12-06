"""Solana as a Guard rail (ADR-0030).

- `payment_transactions.rail_json`: what a non-card rail needs after the hold (Solana: order, buyer, payee,
  USDC amount).
- The agent setting `payment_rail` offers SOLANA (data from journal/data/agent.json).
- `platform_open_holds_base()` counts every confirmed hold not yet settled or returned, whichever flow made it
  (the old cart flow or the Guard), so the escrow invariant covers both.
Forward-only like 0039.
"""

from __future__ import annotations

import json
from collections.abc import Sequence
from pathlib import Path

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision: str = "0040"
down_revision: str | None = "0039"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

ROOT = Path(__file__).resolve().parents[2]


def upgrade() -> None:
    op.add_column(
        "payment_transactions",
        sa.Column("rail_json", JSONB(), nullable=False, server_default=sa.text("'{}'::jsonb")),
    )
    data = json.loads((ROOT / "journal" / "data" / "agent.json").read_text(encoding="utf-8"))
    rail = next(x for x in data["settings"] if x["key"] == "payment_rail")
    op.get_bind().execute(
        sa.text(
            "UPDATE agent_setting_defs SET options = CAST(:o AS jsonb), hint_ka = :hk, hint_en = :he "
            "WHERE key = 'payment_rail'"
        ),
        {"o": json.dumps(rail["options"]), "hk": rail["hint_ka"], "he": rail["hint_en"]},
    )
    op.execute(
        """
        CREATE OR REPLACE FUNCTION platform_open_holds_base() RETURNS bigint
        LANGUAGE sql STABLE SECURITY DEFINER SET search_path = public, pg_temp AS $$
            SELECT coalesce(sum(h.amount_base), 0)::bigint FROM solana_txs h
            WHERE h.kind = 'hold' AND h.status = 'confirmed' AND NOT EXISTS (
                SELECT 1 FROM solana_txs x WHERE x.order_id = h.order_id
                AND x.kind IN ('settle', 'refund') AND x.status = 'confirmed')
        $$
        """
    )


def downgrade() -> None:
    raise RuntimeError("0040 is forward-only")
