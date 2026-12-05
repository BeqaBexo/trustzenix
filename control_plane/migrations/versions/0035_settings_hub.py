"""Settings hub content in the database (ADR-0027): the side menu's sections (order, icon, path, what each is
for) and the texts of the new settings screens, seeded from content/data/settings.json. Platform table, no
RLS; the app role only reads.

Revision ID: 0035
Revises: 0034
"""

import json
import os
import re
from collections.abc import Sequence
from pathlib import Path

import sqlalchemy as sa
from alembic import op

revision: str = "0035"
down_revision: str | None = "0034"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

DATA = Path(__file__).resolve().parents[2] / "content" / "data" / "settings.json"


def _app_role() -> str:
    role = os.environ.get("DB_APP_ROLE", "trustzenix_app")
    if not re.fullmatch(r"[a-z_][a-z0-9_]{0,62}", role):
        raise RuntimeError(f"DB_APP_ROLE is not a plain role name: {role!r}")
    return role


def upgrade() -> None:
    op.create_table(
        "settings_sections",
        sa.Column("code", sa.String(), primary_key=True),
        sa.Column("sort", sa.Integer(), nullable=False),
        sa.Column("part", sa.String(), nullable=False),
        sa.Column("icon", sa.String(), nullable=False),
        sa.Column("path", sa.String(), nullable=False),
        sa.Column("name_ka", sa.String(), nullable=False),
        sa.Column("name_en", sa.String(), nullable=False),
        sa.Column("desc_ka", sa.String(), nullable=False),
        sa.Column("desc_en", sa.String(), nullable=False),
    )
    op.execute(f"GRANT SELECT ON settings_sections TO {_app_role()}")
    data = json.loads(DATA.read_text(encoding="utf-8"))
    conn = op.get_bind()
    for t in data["texts"]:
        conn.execute(
            sa.text(
                "INSERT INTO content_texts (key, screen, ka, en) VALUES (:key, :screen, :ka, :en) "
                "ON CONFLICT (key) DO NOTHING"
            ),
            t | {"screen": data["screen"]},
        )
    for row in data["sections"]:
        conn.execute(
            sa.text(
                "INSERT INTO settings_sections (code, sort, part, icon, path, name_ka, name_en, desc_ka, "
                "desc_en) VALUES (:code, :sort, :part, :icon, :path, :name_ka, :name_en, :desc_ka, :desc_en)"
            ),
            row,
        )


def downgrade() -> None:
    op.execute("DELETE FROM content_texts WHERE screen = 'settings'")
    op.drop_table("settings_sections")
