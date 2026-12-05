"""Journal data fixes after the first click-through (user: no page may scroll): AUTO_IMPORT gets a separate
"body and engine" step; the shared title field gets a neutral example (it serves every industry).

Revision ID: 0024
Revises: 0023
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

from control_plane.journal import data

revision: str = "0024"
down_revision: str | None = "0023"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    conn = op.get_bind()
    seed = data.load()
    step = sa.text(
        "UPDATE industry_fields SET step = CAST(:step AS integer) WHERE profile_code = 'AUTO_AUCTION_AI' "
        "AND field_key = CAST(:key AS text)"
    )
    for u in seed["industry_fields"]["AUTO_AUCTION_AI"]:
        conn.execute(step, {"step": u["step"], "key": u["field_key"]})
    title = next(f for f in seed["field_definitions"] if f["key"] == "title")
    conn.execute(
        sa.text(
            "UPDATE field_definitions SET hint_ka = :hk, hint_en = :he, placeholder_ka = :pk, placeholder_en = :pe "
            "WHERE key = 'title'"
        ),
        {"hk": title["hint_ka"], "he": title["hint_en"], "pk": title["placeholder_ka"], "pe": title["placeholder_en"]},
    )


def downgrade() -> None:
    raise RuntimeError("0024 is forward-only")
