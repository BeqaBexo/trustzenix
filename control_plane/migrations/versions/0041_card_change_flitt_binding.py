"""Changing the bound card and binding a card through Flitt (ADR-0031): the mandate keeps the Flitt card's
mask and the checkout order of a binding in progress. Forward-only like 0040."""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0041"
down_revision: str | None = "0040"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("mandates", sa.Column("flitt_card_mask", sa.String(), nullable=True))
    op.add_column("mandates", sa.Column("flitt_binding_id", sa.String(), nullable=True))


def downgrade() -> None:
    raise RuntimeError("0041 is forward-only")
