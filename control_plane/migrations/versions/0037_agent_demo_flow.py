"""Agent demo flow (ADR-0028): catalogue sources as configuration, a company's own sources, the analyst.

- agent_adapters: a company may add its own source (tenant_id, row-level security: shared rows are read by
  everyone, own rows only by their company). The DummyJSON catalogue rows come from journal/data/agent.json.
- candidate_assessments: the analyst's advice per candidate (rules or LLM), tenant-isolated.
- Car makes the catalogue carries (dictionary rows) and the analyst's texts and thresholds
  (content/data/analyst.json).
- Rails (§D): the agent settings `payment_rail` and `hold_on_approval`, the mandate's Flitt card token, the
  Flitt double's test card, and the release / refund notifications.

Revision ID: 0037
Revises: 0036
"""

import json
import os
import re
from collections.abc import Sequence
from pathlib import Path

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision: str = "0037"
down_revision: str | None = "0036"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

ROOT = Path(__file__).resolve().parents[2]
NEW_MAKES = ("Dodge", "Chrysler")
NEW_SETTINGS = ("payment_rail", "hold_on_approval")
NEW_EVENTS = ("payment_released", "payment_refunded")
DEF_COLS = ("key", "section", "value_type", "unit", "min_value", "max_value", "is_locked", "sum_group",
            "label_ka", "label_en", "hint_ka", "hint_en", "sort")  # fmt: skip


def _app_role() -> str:
    role = os.environ.get("DB_APP_ROLE", "trustzenix_app")
    if not re.fullmatch(r"[a-z_][a-z0-9_]{0,62}", role):
        raise RuntimeError(f"DB_APP_ROLE is not a plain role name: {role!r}")
    return role


def upgrade() -> None:
    role = _app_role()
    op.add_column("agent_adapters", sa.Column("tenant_id", sa.String(), sa.ForeignKey("tenants.id"), nullable=True))
    op.add_column("agent_adapters", sa.Column("created_by", sa.String(), nullable=True))
    op.execute("ALTER TABLE agent_adapters ENABLE ROW LEVEL SECURITY")
    op.execute(
        "CREATE POLICY read_own_and_shared ON agent_adapters FOR SELECT "
        "USING (tenant_id IS NULL OR tenant_id = app_tenant())"
    )
    op.execute(
        "CREATE POLICY write_own ON agent_adapters FOR ALL "
        "USING (tenant_id IS NOT DISTINCT FROM app_tenant()) "
        "WITH CHECK (tenant_id IS NOT DISTINCT FROM app_tenant())"
    )
    op.execute(f"GRANT SELECT, INSERT, UPDATE ON agent_adapters TO {role}")

    op.create_table(
        "candidate_assessments",
        sa.Column("id", sa.BigInteger(), sa.Identity(), primary_key=True),
        sa.Column("tenant_id", sa.String(), sa.ForeignKey("tenants.id"), nullable=False, index=True),
        sa.Column("candidate_id", sa.BigInteger(), sa.ForeignKey("candidates.id"), nullable=False, index=True),
        sa.Column("mode", sa.String(), nullable=False),
        sa.Column("model", sa.String(), nullable=True),
        sa.Column("recommendation", sa.String(), nullable=False),
        sa.Column("value_score", sa.Integer(), nullable=False),
        sa.Column("confidence", sa.Integer(), nullable=False),
        sa.Column("summary_json", JSONB(), nullable=False, server_default="{}"),
        sa.Column("pros_json", JSONB(), nullable=False, server_default="[]"),
        sa.Column("cons_json", JSONB(), nullable=False, server_default="[]"),
        sa.Column("risks_json", JSONB(), nullable=False, server_default="[]"),
        sa.Column("brief_hash", sa.String(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("now()")),
        sa.CheckConstraint("recommendation IN ('BUY', 'WAIT', 'SKIP')", name="ck_assessment_recommendation"),
        sa.CheckConstraint("value_score BETWEEN 0 AND 100 AND confidence BETWEEN 0 AND 100", name="ck_assessment_scores"),
    )
    op.execute("ALTER TABLE candidate_assessments ENABLE ROW LEVEL SECURITY")
    op.execute(
        "CREATE POLICY tenant_isolation ON candidate_assessments "
        "USING (tenant_id = app_tenant()) WITH CHECK (tenant_id = app_tenant())"
    )
    op.execute(f"GRANT SELECT, INSERT ON candidate_assessments TO {role}")
    op.execute(f"GRANT USAGE ON SEQUENCE candidate_assessments_id_seq TO {role}")
    op.add_column("mandates", sa.Column("flitt_token_enc", sa.Text(), nullable=True))
    _data()
    _rails()
    _templates()


def _data() -> None:
    conn = op.get_bind()
    agent = json.loads((ROOT / "journal" / "data" / "agent.json").read_text(encoding="utf-8"))
    upsert = sa.text(
        "INSERT INTO agent_adapters (code, profile_code, name_ka, name_en, kind, base_url, auth, provider, "
        "config_json) VALUES (:code, :profile_code, :name_ka, :name_en, :kind, :base_url, :auth, :provider, "
        "CAST(:config AS jsonb)) ON CONFLICT (code) DO NOTHING"
    )
    keys = ("code", "profile_code", "name_ka", "name_en", "kind", "base_url", "auth", "provider")
    for a in agent["adapters"]:
        if a["code"].startswith("dummyjson_"):
            conn.execute(upsert, {k: a.get(k) for k in keys} | {"config": json.dumps(a["config"])})
    for i, make in enumerate(NEW_MAKES, start=100):
        conn.execute(
            sa.text(
                "INSERT INTO dictionaries (kind, code, label_ka, label_en, sort) "
                "SELECT 'make', CAST(:code AS text), :code, :code, :sort WHERE NOT EXISTS "
                "(SELECT 1 FROM dictionaries WHERE tenant_id IS NULL AND kind = 'make' AND code = CAST(:code AS text))"
            ),
            {"code": make, "sort": i},
        )
    data = json.loads((ROOT / "content" / "data" / "analyst.json").read_text(encoding="utf-8"))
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
                "INSERT INTO platform_settings (key, value, note) VALUES (:k, :v, :n) ON CONFLICT (key) DO NOTHING"
            ),
            {"k": key, "v": value, "n": note},
        )


def _rails() -> None:
    conn = op.get_bind()
    agent = json.loads((ROOT / "journal" / "data" / "agent.json").read_text(encoding="utf-8"))
    for s in agent["settings"]:
        if s["key"] not in NEW_SETTINGS:
            continue
        row = {c: s[c] for c in DEF_COLS} | {
            "default_value": json.dumps(s["default_value"]),
            "options": json.dumps(s["options"]) if s["options"] else None,
        }
        conn.execute(
            sa.text(
                f"INSERT INTO agent_setting_defs ({', '.join(DEF_COLS)}, default_value, options) VALUES "
                f"({', '.join(':' + c for c in DEF_COLS)}, CAST(:default_value AS jsonb), CAST(:options AS jsonb)) "
                "ON CONFLICT (key) DO NOTHING"
            ),
            row,
        )
    conn.execute(
        sa.text(
            "INSERT INTO platform_settings (key, value, note) VALUES ('payments.flitt_test_rectoken', "
            "'flitt_test_rectoken_4417', 'The Flitt contract double''s built-in test card token (demo only).') "
            "ON CONFLICT (key) DO NOTHING"
        )
    )
    events = json.loads((ROOT / "notify" / "events.json").read_text(encoding="utf-8"))
    for e in events["events"]:
        if e["code"] not in NEW_EVENTS:
            continue
        conn.execute(
            sa.text(
                "INSERT INTO notification_events (code, label_ka, label_en, sort, group_code, desc_ka, "
                "desc_en, channels, default_channels, urgent, amount_based) VALUES (:code, :label_ka, "
                ":label_en, :sort, :group_code, :desc_ka, :desc_en, CAST(:channels AS jsonb), "
                "CAST(:default_channels AS jsonb), :urgent, :amount_based) ON CONFLICT (code) DO NOTHING"
            ),
            e | {"channels": json.dumps(e["channels"]), "default_channels": json.dumps(e["default_channels"])},
        )


def _templates() -> None:
    """SMS / e-mail texts move from a file into the database: platform defaults in content_texts (one per
    event), a company's own wording in notification_templates."""
    op.create_table(
        "notification_templates",
        sa.Column("tenant_id", sa.String(), sa.ForeignKey("tenants.id"), primary_key=True),
        sa.Column("code", sa.String(), primary_key=True),
        sa.Column("ka", sa.Text(), nullable=False),
        sa.Column("en", sa.Text(), nullable=False),
        sa.Column("updated_by", sa.String(), nullable=True),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("now()")),
        sa.CheckConstraint("length(ka) BETWEEN 1 AND 1000 AND length(en) BETWEEN 1 AND 1000", name="ck_tpl_len"),
    )
    op.execute("ALTER TABLE notification_templates ENABLE ROW LEVEL SECURITY")
    op.execute(
        "CREATE POLICY tenant_isolation ON notification_templates USING (tenant_id = app_tenant()) "
        "WITH CHECK (tenant_id = app_tenant())"
    )
    op.execute(f"GRANT SELECT, INSERT, UPDATE, DELETE ON notification_templates TO {_app_role()}")
    conn = op.get_bind()
    hub = json.loads((ROOT / "content" / "data" / "settings.json").read_text(encoding="utf-8"))
    for t in hub["texts"]:
        conn.execute(
            sa.text(
                "INSERT INTO content_texts (key, screen, ka, en) VALUES (:key, :screen, :ka, :en) "
                "ON CONFLICT (key) DO NOTHING"
            ),
            t | {"screen": hub["screen"]},
        )
    for row in hub["sections"]:
        conn.execute(
            sa.text(
                "INSERT INTO settings_sections (code, sort, part, icon, path, name_ka, name_en, desc_ka, "
                "desc_en) VALUES (:code, :sort, :part, :icon, :path, :name_ka, :name_en, :desc_ka, :desc_en) "
                "ON CONFLICT (code) DO NOTHING"
            ),
            row,
        )
    for screen in ("notify", "security"):
        _content(conn, screen)


def _content(conn: sa.engine.Connection, screen: str) -> None:
    """A screen's texts and settings from content/data (platform defaults; an admin changes them in SQL)."""
    data = json.loads((ROOT / "content" / "data" / f"{screen}.json").read_text(encoding="utf-8"))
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
                "INSERT INTO platform_settings (key, value, note) VALUES (:k, :v, :n) ON CONFLICT (key) DO NOTHING"
            ),
            {"k": key, "v": value, "n": note},
        )


def downgrade() -> None:
    raise RuntimeError("0037 is forward-only")
