"""The journal agent (Journal spec §11, J4–J5, ADR-0023 item 4): an outbox so a submitted request always reaches
the agent (written in the submit transaction), candidates with their explanations, demo source feeds as data,
and how each field is compared with an offer (`field_definitions.match_mode`, data, not code).

Revision ID: 0027
Revises: 0026
"""

import json
import os
import re
from collections.abc import Sequence
from pathlib import Path

import sqlalchemy as sa
from alembic import op

revision: str = "0027"
down_revision: str | None = "0026"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

JSONB = sa.dialects.postgresql.JSONB
DATA = Path(__file__).resolve().parents[2] / "journal" / "data"
SETTINGS = [
    ("journal.top_n", "5", "Candidates kept per line (the best by score)."),
    ("journal.watch_interval_s", "60", "How often WATCHING requests search again, seconds (demo: every minute)."),
    ("journal.outbox_interval_s", "2", "How often the agent picks up newly submitted requests, seconds."),
]


def _app_role() -> str:
    role = os.environ.get("DB_APP_ROLE", "trustzenix_app")
    if not re.fullmatch(r"[a-z_][a-z0-9_]{0,62}", role):
        raise RuntimeError(f"DB_APP_ROLE is not a plain role name: {role!r}")
    return role


def upgrade() -> None:
    op.add_column("field_definitions", sa.Column("match_mode", sa.String(), nullable=True))
    op.create_table(
        "journal_outbox",
        sa.Column("id", sa.BigInteger(), sa.Identity(), primary_key=True),
        sa.Column("tenant_id", sa.String(), sa.ForeignKey("tenants.id"), nullable=False, index=True),
        sa.Column("topic", sa.String(), nullable=False),
        sa.Column("payload_json", JSONB(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("now()")),
        sa.Column("processed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("attempts", sa.Integer(), nullable=False, server_default="0"),
    )
    op.create_table(
        "candidates",
        sa.Column("id", sa.BigInteger(), sa.Identity(), primary_key=True),
        sa.Column("tenant_id", sa.String(), sa.ForeignKey("tenants.id"), nullable=False, index=True),
        sa.Column("request_id", sa.BigInteger(), sa.ForeignKey("requests.id"), nullable=False, index=True),
        sa.Column("revision", sa.Integer(), nullable=False),
        sa.Column("line_no", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("source", sa.String(), nullable=False),
        sa.Column("external_ref", sa.String(), nullable=False),
        sa.Column("offer_snapshot_json", JSONB(), nullable=False),
        sa.Column("score", sa.Integer(), nullable=False),
        sa.Column("match_json", JSONB(), nullable=False),
        sa.Column("status", sa.String(), nullable=False, server_default="NEW"),  # NEW|SELECTED|REJECTED|EXCLUDED
        sa.Column("reason", sa.String(), nullable=True),
        sa.Column("found_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("now()")),
        sa.UniqueConstraint("request_id", "revision", "line_no", "source", "external_ref", name="uq_candidate"),
    )
    op.create_table(
        "source_offers",  # demo feeds (Copart, China market, suppliers, regions, exchange) as data
        sa.Column("id", sa.BigInteger(), sa.Identity(), primary_key=True),
        sa.Column("profile_code", sa.String(), sa.ForeignKey("industry_profiles.code"), nullable=False),
        sa.Column("source", sa.String(), nullable=False),
        sa.Column("external_ref", sa.String(), nullable=False),
        sa.Column("title", sa.String(), nullable=False),
        sa.Column("price_minor", sa.BigInteger(), nullable=False),
        sa.Column("currency", sa.String(3), nullable=False),
        sa.Column("attrs_json", JSONB(), nullable=False),
        sa.Column("active", sa.Boolean(), nullable=False, server_default="true"),
        sa.Column("posted_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("now()")),
        sa.UniqueConstraint("source", "external_ref", name="uq_source_offer"),
    )
    role = _app_role()
    for table in ("journal_outbox", "candidates"):
        op.execute(f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY")
        op.execute(
            f"CREATE POLICY tenant_isolation ON {table} USING (tenant_id = app_tenant()) WITH CHECK (tenant_id = app_tenant())"
        )
        op.execute(f"GRANT SELECT, INSERT, UPDATE ON {table} TO {role}")
    op.execute(f"GRANT SELECT ON source_offers TO {role}")
    conn = op.get_bind()
    modes = json.loads((DATA / "match_modes.json").read_text(encoding="utf-8"))
    for key, mode in modes.items():
        conn.execute(sa.text("UPDATE field_definitions SET match_mode = :m WHERE key = :k"), {"m": mode, "k": key})
    insert = sa.text(
        "INSERT INTO source_offers (profile_code, source, external_ref, title, price_minor, currency, attrs_json) "
        "VALUES (:profile_code, :source, :external_ref, :title, :price_minor, :currency, CAST(:attrs AS jsonb)) "
        "ON CONFLICT (source, external_ref) DO NOTHING"
    )
    for o in json.loads((DATA / "offers.json").read_text(encoding="utf-8")):
        conn.execute(insert, {k: o[k] for k in ("profile_code", "source", "external_ref", "title", "price_minor", "currency")} | {"attrs": json.dumps(o["attrs"])})
    for key, value, note in SETTINGS:
        conn.execute(
            sa.text("INSERT INTO platform_settings (key, value, note) VALUES (:k, :v, :n) ON CONFLICT (key) DO NOTHING"),
            {"k": key, "v": value, "n": note},
        )


def downgrade() -> None:
    raise RuntimeError("0027 is forward-only")
