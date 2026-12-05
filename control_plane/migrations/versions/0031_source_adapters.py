"""Real source adapters (ADR-0025): the provider behind an adapter, a company's connection (environment,
status, non-secret settings), its encrypted credentials (write-only), and the offers a company's own
sources bring in.

Revision ID: 0031
Revises: 0030
"""

import json
import os
import re
from collections.abc import Sequence
from pathlib import Path

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision: str = "0031"
down_revision: str | None = "0030"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

ROOT = Path(__file__).resolve().parents[2]
SETTINGS = (
    ("sources.watch_interval_s", "900", "How often a live source is asked again for watched requests (s)."),
    ("sources.offer_max_age_s", "300", "A live offer older than this is asked again before paying (s)."),
)


def _app_role() -> str:
    role = os.environ.get("DB_APP_ROLE", "trustzenix_app")
    if not re.fullmatch(r"[a-z_][a-z0-9_]{0,62}", role):
        raise RuntimeError(f"DB_APP_ROLE is not a plain role name: {role!r}")
    return role


def _tenant_rls(table: str) -> None:
    op.execute(f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY")
    op.execute(
        f"CREATE POLICY tenant_isolation ON {table} "
        "USING (tenant_id = app_tenant()) WITH CHECK (tenant_id = app_tenant())"
    )


def upgrade() -> None:
    op.add_column("agent_adapters", sa.Column("provider", sa.String(), nullable=True))  # NULL = demo feed
    op.add_column("agent_adapters", sa.Column("config_json", JSONB(), nullable=False, server_default="{}"))
    for column in (
        sa.Column("environment", sa.String(), nullable=True),
        sa.Column("settings_json", JSONB(), nullable=False, server_default="{}"),  # non-secret settings
        sa.Column("status", sa.String(), nullable=True),  # connected | error
        sa.Column("last_ok_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_fetch_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_error", sa.String(), nullable=True),
        sa.Column("connected_by", sa.String(), nullable=True),
    ):
        op.add_column("company_adapters", column)
    op.create_table(
        "company_source_credentials",
        sa.Column("id", sa.BigInteger(), sa.Identity(), primary_key=True),
        sa.Column("tenant_id", sa.String(), sa.ForeignKey("tenants.id"), nullable=False, index=True),
        sa.Column("adapter_code", sa.String(), sa.ForeignKey("agent_adapters.code"), nullable=False),
        sa.Column("field_key", sa.String(), nullable=False),
        sa.Column("secret_enc", sa.Text(), nullable=False),  # Fernet; never returned by the API
        sa.Column("last4", sa.String(4), nullable=False),
        sa.Column("updated_by", sa.String(), nullable=True),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("now()")),
        sa.UniqueConstraint("tenant_id", "adapter_code", "field_key", name="uq_source_credential"),
    )
    op.add_column(
        "source_offers",
        sa.Column("tenant_id", sa.String(), sa.ForeignKey("tenants.id"), nullable=True, index=True),
    )
    op.add_column("source_offers", sa.Column("url", sa.String(), nullable=True))
    op.add_column("source_offers", sa.Column("fetched_at", sa.DateTime(timezone=True), nullable=True))
    op.drop_constraint("uq_source_offer", "source_offers", type_="unique")
    op.execute(
        "CREATE UNIQUE INDEX uq_source_offer_owner "
        "ON source_offers (coalesce(tenant_id, ''), source, external_ref)"
    )
    role = _app_role()
    _tenant_rls("company_source_credentials")
    op.execute(f"GRANT SELECT, INSERT, UPDATE, DELETE ON company_source_credentials TO {role}")
    # Demo feeds (tenant_id NULL) are read by every company and written only outside any company (the seed);
    # a company's own source rows are its own (the same rule as shared dictionaries, migration 0022).
    op.execute("ALTER TABLE source_offers ENABLE ROW LEVEL SECURITY")
    op.execute(
        "CREATE POLICY read_own_and_shared ON source_offers FOR SELECT "
        "USING (tenant_id IS NULL OR tenant_id = app_tenant())"
    )
    op.execute(
        "CREATE POLICY write_own ON source_offers FOR ALL "
        "USING (tenant_id IS NOT DISTINCT FROM app_tenant()) "
        "WITH CHECK (tenant_id IS NOT DISTINCT FROM app_tenant())"
    )
    op.execute(f"GRANT SELECT, INSERT, UPDATE ON source_offers TO {role}")
    op.execute(f"GRANT USAGE ON SEQUENCE source_offers_id_seq TO {role}")
    op.execute(f"GRANT DELETE ON company_adapters TO {role}")
    _data()


def _data() -> None:
    conn = op.get_bind()
    agent = json.loads((ROOT / "journal" / "data" / "agent.json").read_text(encoding="utf-8"))
    upsert = sa.text(
        "INSERT INTO agent_adapters (code, profile_code, name_ka, name_en, kind, base_url, auth, provider, "
        "config_json) VALUES (:code, :profile_code, :name_ka, :name_en, :kind, :base_url, :auth, :provider, "
        "CAST(:config AS jsonb)) ON CONFLICT (code) DO UPDATE SET provider = EXCLUDED.provider, "
        "config_json = EXCLUDED.config_json"
    )
    keys = ("code", "profile_code", "name_ka", "name_en", "kind", "base_url", "auth", "provider")
    for a in agent["adapters"]:
        conn.execute(upsert, {k: a.get(k) for k in keys} | {"config": json.dumps(a.get("config") or {})})
    seed = json.loads((ROOT / "journal" / "data" / "seed.json").read_text(encoding="utf-8"))
    for i, d in enumerate(seed["dictionaries"]["market"], start=1):
        conn.execute(
            sa.text(
                "INSERT INTO dictionaries (kind, code, label_ka, label_en, sort) "
                "SELECT 'market', CAST(:code AS text), :ka, :en, :sort WHERE NOT EXISTS "
                "(SELECT 1 FROM dictionaries WHERE tenant_id IS NULL "
                "AND kind = 'market' AND code = CAST(:code AS text))"
            ),
            {"code": d["code"], "ka": d["label_ka"], "en": d["label_en"], "sort": i},
        )
    for key, value, description in SETTINGS:
        conn.execute(
            sa.text(
                "INSERT INTO platform_settings (key, value, note) VALUES (:k, :v, :d) "
                "ON CONFLICT (key) DO NOTHING"
            ),
            {"k": key, "v": value, "d": description},
        )


def downgrade() -> None:
    op.execute("DROP POLICY IF EXISTS read_own_and_shared ON source_offers")
    op.execute("DROP POLICY IF EXISTS write_own ON source_offers")
    op.execute("ALTER TABLE source_offers DISABLE ROW LEVEL SECURITY")
    op.execute("DELETE FROM source_offers WHERE tenant_id IS NOT NULL")
    op.execute("DROP INDEX IF EXISTS uq_source_offer_owner")
    op.create_unique_constraint("uq_source_offer", "source_offers", ["source", "external_ref"])
    for column in ("fetched_at", "url", "tenant_id"):
        op.drop_column("source_offers", column)
    op.drop_table("company_source_credentials")
    for column in (
        "connected_by", "last_error", "last_fetch_at", "last_ok_at", "status", "settings_json", "environment"
    ):  # fmt: skip
        op.drop_column("company_adapters", column)
    op.execute(
        "DELETE FROM company_adapters WHERE adapter_code IN "
        "(SELECT code FROM agent_adapters WHERE provider IS NOT NULL)"
    )
    op.execute("DELETE FROM agent_adapters WHERE provider IS NOT NULL")
    op.drop_column("agent_adapters", "config_json")
    op.drop_column("agent_adapters", "provider")
