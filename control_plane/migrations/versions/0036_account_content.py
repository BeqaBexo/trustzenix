"""Account screen content in the database (ADR-0027 amendment): the personal account screen's texts and
tunables, seeded from content/data/account.json into the existing content_texts and platform_settings; and the
settings hub's lists (plan rows, log filters) from content/data/settings.json, which 0035 did not seed.

Revision ID: 0036
Revises: 0035
"""

import json
from collections.abc import Sequence
from pathlib import Path

import sqlalchemy as sa
from alembic import op

revision: str = "0036"
down_revision: str | None = "0035"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

DATA = Path(__file__).resolve().parents[2] / "content" / "data" / "account.json"
HUB = DATA.with_name("settings.json")


def upgrade() -> None:
    conn = op.get_bind()
    data = json.loads(DATA.read_text(encoding="utf-8"))
    for t in data["texts"]:
        conn.execute(
            sa.text(
                "INSERT INTO content_texts (key, screen, ka, en) VALUES (:key, :screen, :ka, :en) "
                "ON CONFLICT (key) DO NOTHING"
            ),
            t | {"screen": data["screen"]},
        )
    hub = json.loads(HUB.read_text(encoding="utf-8"))
    for key, value, note in data["settings"] + hub["settings"]:
        conn.execute(
            sa.text(
                "INSERT INTO platform_settings (key, value, note) VALUES (:k, :v, :n) "
                "ON CONFLICT (key) DO NOTHING"
            ),
            {"k": key, "v": value, "n": note},
        )


def downgrade() -> None:
    op.execute("DELETE FROM content_texts WHERE screen = 'account'")
    op.execute("DELETE FROM platform_settings WHERE key LIKE 'account.%' OR key LIKE 'settings.%'")
