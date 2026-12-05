"""Solana Devnet rail (spec-solana §5.1, ADR-0016): sealed wallet keys, payment methods, Solana transactions,
wallet challenges, rail state; merchants.accepted_rails/solana_wallet, payments.currency, users.preferred_rail

Revision ID: 0010
Revises: 0009
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision: str = "0010"
down_revision: str | None = "0009"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

TS = sa.DateTime(timezone=True)
NOW = sa.text("now()")


def upgrade() -> None:
    op.add_column(
        "merchants",
        sa.Column("accepted_rails", JSONB, nullable=False, server_default=sa.text("""'["tbc"]'::jsonb""")),
    )
    op.add_column("merchants", sa.Column("solana_wallet", sa.String(), nullable=True))
    op.add_column("payments", sa.Column("currency", sa.String(), nullable=False, server_default="GEL"))
    op.add_column("users", sa.Column("preferred_rail", sa.String(), nullable=False, server_default="tbc"))
    op.create_table(
        "wallet_keys",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("kind", sa.String(), nullable=False),
        sa.Column("user_id", sa.String(), nullable=True, index=True),
        sa.Column("pubkey", sa.String(), nullable=False, unique=True),
        sa.Column("enc_dek", sa.LargeBinary(), nullable=False),
        sa.Column("enc_secret", sa.LargeBinary(), nullable=False),
        sa.Column("nonce", sa.LargeBinary(), nullable=False),
        sa.Column("created_at", TS, nullable=False, server_default=NOW),
        sa.Column("destroyed_at", TS, nullable=True),
    )
    op.create_index(
        "uq_wallet_key_system",
        "wallet_keys",
        ["kind"],
        unique=True,
        postgresql_where=sa.text("user_id IS NULL AND destroyed_at IS NULL"),
    )
    op.create_index(
        "uq_wallet_key_user",
        "wallet_keys",
        ["kind", "user_id"],
        unique=True,
        postgresql_where=sa.text("user_id IS NOT NULL AND destroyed_at IS NULL"),
    )
    op.create_table(
        "payment_methods",
        sa.Column("id", sa.String(), primary_key=True),
        sa.Column("user_id", sa.String(), nullable=False, index=True),
        sa.Column("rail", sa.String(), nullable=False),
        sa.Column("mode", sa.String(), nullable=False),
        sa.Column("display", sa.String(), nullable=False),
        sa.Column("sol_owner", sa.String(), nullable=False),
        sa.Column("sol_ata", sa.String(), nullable=False),
        sa.Column("agent_pubkey", sa.String(), nullable=True),
        sa.Column("delegated_base", sa.BigInteger(), nullable=False, server_default="0"),
        sa.Column("status", sa.String(), nullable=False),
        sa.Column("approve_signature", sa.String(), nullable=True),
        sa.Column("created_at", TS, nullable=False, server_default=NOW),
        sa.Column("updated_at", TS, nullable=False, server_default=NOW),
        sa.Column("last_used_at", TS, nullable=True),
    )
    op.create_index(
        "uq_one_active_solana_method",
        "payment_methods",
        ["user_id", "rail"],
        unique=True,
        postgresql_where=sa.text("status = 'active'"),
    )
    op.create_table(
        "solana_txs",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("order_id", sa.String(), nullable=False, index=True),
        sa.Column("kind", sa.String(), nullable=False),
        sa.Column("signature", sa.String(), nullable=False, unique=True),
        sa.Column("amount_base", sa.BigInteger(), nullable=False, server_default="0"),
        sa.Column("refund_base", sa.BigInteger(), nullable=False, server_default="0"),
        sa.Column("memo", sa.String(), nullable=False),
        sa.Column("blockhash", sa.String(), nullable=False),
        sa.Column("last_valid_block_height", sa.BigInteger(), nullable=False),
        sa.Column("status", sa.String(), nullable=False),
        sa.Column("slot", sa.BigInteger(), nullable=True),
        sa.Column("error", sa.String(), nullable=True),
        sa.Column("created_at", TS, nullable=False, server_default=NOW),
        sa.Column("updated_at", TS, nullable=False, server_default=NOW),
        sa.CheckConstraint("amount_base >= 0 AND refund_base >= 0", name="ck_solana_tx_amounts"),
    )
    op.create_index(
        "uq_solana_tx_live",
        "solana_txs",
        ["order_id", "kind"],
        unique=True,
        postgresql_where=sa.text("status NOT IN ('expired', 'failed')"),
    )
    op.create_table(
        "wallet_challenges",
        sa.Column("id", sa.String(), primary_key=True),
        sa.Column("user_id", sa.String(), nullable=False, index=True),
        sa.Column("purpose", sa.String(), nullable=False),
        sa.Column("address", sa.String(), nullable=False),
        sa.Column("value", sa.String(), nullable=False),
        sa.Column("method_id", sa.String(), nullable=True),
        sa.Column("expires_at", TS, nullable=False),
        sa.Column("used_at", TS, nullable=True),
        sa.Column("created_at", TS, nullable=False, server_default=NOW),
    )
    op.create_table(
        "rail_state",
        sa.Column("rail", sa.String(), primary_key=True),
        sa.Column("halted", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("reason", sa.String(), nullable=True),
        sa.Column("last_check_json", JSONB, nullable=True),
        sa.Column("updated_at", TS, nullable=False, server_default=NOW),
    )


def downgrade() -> None:
    for table in ("rail_state", "wallet_challenges", "solana_txs", "payment_methods", "wallet_keys"):
        op.drop_table(table)
    op.drop_column("users", "preferred_rail")
    op.drop_column("payments", "currency")
    op.drop_column("merchants", "solana_wallet")
    op.drop_column("merchants", "accepted_rails")
