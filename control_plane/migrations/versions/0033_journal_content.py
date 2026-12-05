"""Journal list content in the database (ADR-0026): the screen's texts, how each request status reads
(name, tone, what happens now), the filter groups and the screen's tunables, seeded from
content/data/journal.json. Platform tables, no RLS; the app role only reads.

Revision ID: 0033
Revises: 0032
"""

import json
import os
import re
from collections.abc import Sequence
from pathlib import Path

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision: str = "0033"
down_revision: str | None = "0032"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

DATA = Path(__file__).resolve().parents[2] / "content" / "data" / "journal.json"


def _app_role() -> str:
    role = os.environ.get("DB_APP_ROLE", "trustzenix_app")
    if not re.fullmatch(r"[a-z_][a-z0-9_]{0,62}", role):
        raise RuntimeError(f"DB_APP_ROLE is not a plain role name: {role!r}")
    return role


def upgrade() -> None:
    op.create_table(
        "request_status_views",
        sa.Column("code", sa.String(), primary_key=True),
        sa.Column("sort", sa.Integer(), nullable=False),
        sa.Column("tone", sa.String(), nullable=False),
        sa.Column("live", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("name_ka", sa.String(), nullable=False),
        sa.Column("name_en", sa.String(), nullable=False),
        sa.Column("hint_ka", sa.String(), nullable=False),
        sa.Column("hint_en", sa.String(), nullable=False),
    )
    op.create_table(
        "journal_groups",
        sa.Column("code", sa.String(), primary_key=True),
        sa.Column("sort", sa.Integer(), nullable=False),
        sa.Column("tone", sa.String(), nullable=True),
        sa.Column("name_ka", sa.String(), nullable=False),
        sa.Column("name_en", sa.String(), nullable=False),
        sa.Column("statuses", JSONB(), nullable=False, server_default="[]"),
    )
    op.execute(f"GRANT SELECT ON request_status_views, journal_groups TO {_app_role()}")
    _seed(op.get_bind())


def _seed(conn: sa.Connection) -> None:
    data = json.loads(DATA.read_text(encoding="utf-8"))
    for t in data["texts"]:
        conn.execute(
            sa.text("INSERT INTO content_texts (key, screen, ka, en) VALUES (:key, :screen, :ka, :en)"),
            t | {"screen": data["screen"]},
        )
    for st in data["statuses"]:
        conn.execute(
            sa.text(
                "INSERT INTO request_status_views "
                "(code, sort, tone, live, name_ka, name_en, hint_ka, hint_en) "
                "VALUES (:code, :sort, :tone, :live, :name_ka, :name_en, :hint_ka, :hint_en)"
            ),
            st,
        )
    for g in data["groups"]:
        conn.execute(
            sa.text(
                "INSERT INTO journal_groups (code, sort, tone, name_ka, name_en, statuses) "
                "VALUES (:code, :sort, :tone, :name_ka, :name_en, CAST(:statuses AS jsonb))"
            ),
            g | {"statuses": json.dumps(g["statuses"])},
        )
    for key, value, note in data["settings"]:
        conn.execute(
            sa.text(
                "INSERT INTO platform_settings (key, value, note) VALUES (:k, :v, :n) "
                "ON CONFLICT (key) DO NOTHING"
            ),
            {"k": key, "v": value, "n": note},
        )


def downgrade() -> None:
    op.execute("DELETE FROM platform_settings WHERE key IN ('journal.page_size', 'journal.refresh_seconds')")
    op.execute("DELETE FROM content_texts WHERE screen = 'journal'")
    op.drop_table("journal_groups")
    op.drop_table("request_status_views")
