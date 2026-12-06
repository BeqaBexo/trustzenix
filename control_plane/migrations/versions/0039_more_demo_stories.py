"""Demo stories for the import and auto industries (ADR-0028 §E): the new rows of content/data/story.json
(two step texts, story.IMPORT_LANDED_COST, story.AUTO_AUCTION_AI). Data only; rows already there are kept.
Forward-only like 0038."""

from __future__ import annotations

import json
from collections.abc import Sequence
from pathlib import Path

import sqlalchemy as sa
from alembic import op

revision: str = "0039"
down_revision: str | None = "0038"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

ROOT = Path(__file__).resolve().parents[2]


def upgrade() -> None:
    conn = op.get_bind()
    data = json.loads((ROOT / "content" / "data" / "story.json").read_text(encoding="utf-8"))
    for t in data["texts"]:
        conn.execute(
            sa.text(
                "INSERT INTO content_texts (key, screen, ka, en) VALUES (:key, :screen, :ka, :en) "
                "ON CONFLICT (key) DO NOTHING"
            ),
            t | {"screen": data["screen"]},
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
    raise RuntimeError("0039 is forward-only")
