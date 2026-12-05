"""Home screen content in the database (ADR-0026): the screen's texts (ka + en), the trust pipeline steps and
the screen's tunables, seeded from content/data/home.json. Platform tables, no RLS; the app role only reads.

Revision ID: 0032
Revises: 0031
"""

import json
import os
import re
from collections.abc import Sequence
from pathlib import Path

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision: str = "0032"
down_revision: str | None = "0031"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

DATA = Path(__file__).resolve().parents[2] / "content" / "data" / "home.json"


def _app_role() -> str:
    role = os.environ.get("DB_APP_ROLE", "trustzenix_app")
    if not re.fullmatch(r"[a-z_][a-z0-9_]{0,62}", role):
        raise RuntimeError(f"DB_APP_ROLE is not a plain role name: {role!r}")
    return role


def upgrade() -> None:
    op.create_table(
        "content_texts",
        sa.Column("key", sa.String(), primary_key=True),
        sa.Column("screen", sa.String(), nullable=False, index=True),
        sa.Column("ka", sa.String(), nullable=False),
        sa.Column("en", sa.String(), nullable=False),
    )
    op.create_table(
        "pipeline_stages",
        sa.Column("code", sa.String(), primary_key=True),
        sa.Column("sort", sa.Integer(), nullable=False),
        sa.Column("icon", sa.String(), nullable=False),
        sa.Column("actor", sa.String(), nullable=False),
        sa.Column("name_ka", sa.String(), nullable=False),
        sa.Column("name_en", sa.String(), nullable=False),
        sa.Column("desc_ka", sa.String(), nullable=False),
        sa.Column("desc_en", sa.String(), nullable=False),
        sa.Column("active_on", JSONB(), nullable=False, server_default="[]"),
        sa.Column("blocked_by", JSONB(), nullable=False, server_default="[]"),
        sa.Column("optional", sa.Boolean(), nullable=False, server_default=sa.false()),
    )
    role = _app_role()
    op.execute(f"GRANT SELECT ON content_texts, pipeline_stages TO {role}")
    _seed(op.get_bind())


def _seed(conn: sa.Connection) -> None:
    data = json.loads(DATA.read_text(encoding="utf-8"))
    for t in data["texts"]:
        conn.execute(
            sa.text("INSERT INTO content_texts (key, screen, ka, en) VALUES (:key, 'home', :ka, :en)"),
            t,
        )
    for s in data["pipeline"]:
        conn.execute(
            sa.text(
                "INSERT INTO pipeline_stages (code, sort, icon, actor, name_ka, name_en, desc_ka, desc_en, "
                "active_on, blocked_by, optional) VALUES (:code, :sort, :icon, :actor, :name_ka, :name_en, "
                ":desc_ka, :desc_en, CAST(:active_on AS jsonb), CAST(:blocked_by AS jsonb), :optional)"
            ),
            s | {"active_on": json.dumps(s["active_on"]), "blocked_by": json.dumps(s["blocked_by"])},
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
    op.execute("DELETE FROM platform_settings WHERE key LIKE 'home.%'")
    op.drop_table("pipeline_stages")
    op.drop_table("content_texts")
