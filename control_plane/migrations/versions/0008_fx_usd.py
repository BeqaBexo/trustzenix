"""USD prices (ADR-0014): fx_sync (one NBG sync per day), merchants.currency, offers' frozen FX snapshot

Revision ID: 0008
Revises: 0007
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0008"
down_revision: str | None = "0007"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "fx_sync",
        sa.Column("sync_date", sa.Date(), primary_key=True),
        sa.Column("status", sa.String(), nullable=False),
        sa.Column("attempts", sa.Integer(), nullable=False, server_default=sa.text("0")),
        sa.Column("rates", sa.Integer(), nullable=False, server_default=sa.text("0")),
        sa.Column("lease_until", sa.DateTime(timezone=True), nullable=True),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.add_column(
        "merchants", sa.Column("currency", sa.String(), nullable=False, server_default=sa.text("'GEL'"))
    )
    op.add_column("offers", sa.Column("currency", sa.String(), nullable=False, server_default=sa.text("'GEL'")))
    op.add_column("offers", sa.Column("price_orig_minor", sa.BigInteger(), nullable=True))
    op.add_column("offers", sa.Column("fx_rate", sa.Numeric(14, 6), nullable=True))
    op.add_column("offers", sa.Column("fx_quantity", sa.Integer(), nullable=True))
    op.add_column("offers", sa.Column("fx_date", sa.Date(), nullable=True))


def downgrade() -> None:
    for column in ("fx_date", "fx_quantity", "fx_rate", "price_orig_minor", "currency"):
        op.drop_column("offers", column)
    op.drop_column("merchants", "currency")
    op.drop_table("fx_sync")
