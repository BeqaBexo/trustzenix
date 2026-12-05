"""The demo story (ADR-0028 §E): its page texts and the fashion story (content/data/story.json) and the brand
the story's catalogue sells (Off White). Data only; forward-only like 0037."""

from __future__ import annotations

import json
from collections.abc import Sequence
from pathlib import Path

import sqlalchemy as sa
from alembic import op

revision: str = "0038"
down_revision: str | None = "0037"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

ROOT = Path(__file__).resolve().parents[2]
BRANDS = ("Off White",)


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
    for i, brand in enumerate(BRANDS, start=100):
        conn.execute(
            sa.text(
                "INSERT INTO dictionaries (kind, code, label_ka, label_en, sort) "
                "SELECT 'brand', CAST(:code AS text), :code, :code, :sort WHERE NOT EXISTS (SELECT 1 FROM "
                "dictionaries WHERE tenant_id IS NULL AND kind = 'brand' AND code = CAST(:code AS text))"
            ),
            {"code": brand, "sort": i},
        )
    conn.execute(sa.text("UPDATE settings_sections SET icon = 'send' WHERE code = 'templates' AND icon = 'template'"))


def downgrade() -> None:
    raise RuntimeError("0038 is forward-only")
