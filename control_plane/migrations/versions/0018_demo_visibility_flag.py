"""Which industries a demo visitor sees is a table flag (user request, ADR-0022): `demo_companies.show_in_demo`
(was `active`). More industry types can be added and switched on or off for the demo without code. Company names
stay in Latin script in both languages (brand names).

Revision ID: 0018
Revises: 0017
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0018"
down_revision: str | None = "0017"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.alter_column("demo_companies", "active", new_column_name="show_in_demo")
    rename = sa.text("UPDATE demo_companies SET business_ka = :name WHERE key = :key")
    for key, name in (("SOLANA_CRYPTO", "Solana Crypto"), ("AUTO_IMPORT", "Auto Import")):
        op.get_bind().execute(rename, {"key": key, "name": name})


def downgrade() -> None:
    raise RuntimeError("0018 is forward-only")
