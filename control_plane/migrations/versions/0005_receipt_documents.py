"""receipt_documents (immutable, numbered payment documents) and fx_rates (NBG official rates cache)

Revision ID: 0005
Revises: 0004
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision: str = "0005"
down_revision: str | None = "0004"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "receipt_documents",
        sa.Column("seq", sa.BigInteger(), sa.Identity(always=True), primary_key=True),
        sa.Column("number", sa.String(), nullable=False, unique=True),
        sa.Column("kind", sa.String(), nullable=False),  # payment | refund | verification
        sa.Column("source_id", sa.String(), nullable=False),  # payment id or refund id
        sa.Column("run_id", sa.String(), nullable=True, index=True),
        sa.Column("amount_minor", sa.BigInteger(), nullable=False),
        sa.Column("operation_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("issued_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("now()")),
        sa.Column("doc_json", JSONB(), nullable=False),
        sa.Column("doc_hash", sa.String(), nullable=False),
        sa.UniqueConstraint("kind", "source_id", name="uq_receipt_per_operation"),
    )
    op.create_table(
        "fx_rates",
        sa.Column("rate_date", sa.Date(), primary_key=True),
        sa.Column("code", sa.String(3), primary_key=True),
        sa.Column("quantity", sa.Integer(), nullable=False),
        sa.Column("rate", sa.Numeric(14, 6), nullable=False),  # GEL per `quantity` units, exact decimal
        sa.Column("fetched_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("now()")),
    )


def downgrade() -> None:
    op.drop_table("fx_rates")
    op.drop_table("receipt_documents")
