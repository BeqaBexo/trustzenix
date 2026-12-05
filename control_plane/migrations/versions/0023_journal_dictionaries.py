"""Shared dictionary rows the forms need from the start: brands, assets, the demo wallet (Journal spec §7–§9).
Companies add their own rows on top; nothing is removed.

Revision ID: 0023
Revises: 0022
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

from control_plane.journal import data

revision: str = "0023"
down_revision: str | None = "0022"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    insert = sa.text(
        "INSERT INTO dictionaries (kind, code, label_ka, label_en, sort) SELECT CAST(:kind AS text), CAST(:code AS text), "
        "CAST(:label_ka AS text), CAST(:label_en AS text), CAST(:sort AS integer) WHERE NOT EXISTS (SELECT 1 FROM "
        "dictionaries WHERE tenant_id IS NULL AND kind = CAST(:kind AS text) AND code = CAST(:code AS text))"
    )
    for kind in ("brand", "asset", "wallet"):
        for i, row in enumerate(data.load()["dictionaries"][kind], start=1):
            op.get_bind().execute(insert, {"kind": kind, "sort": i} | row)


def downgrade() -> None:
    raise RuntimeError("0023 is forward-only")
