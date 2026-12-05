"""Guard Service (ADR-0024): payment transactions (0/110/120/313), the append-only ledger and status log, the
industry and overall 24-hour limits as data, the Guard's timings, and the demo purge allowed past request_events.

Revision ID: 0030
Revises: 0029
"""

import json
import os
import re
from collections.abc import Sequence
from pathlib import Path

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision: str = "0030"
down_revision: str | None = "0029"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

ROOT = Path(__file__).resolve().parents[2]
SETTINGS = (
    ("guard.timeout_interval_s", "15", "How often the Guard expires unanswered 110 approvals (seconds)."),
    (
        "guard.release_interval_s",
        "30",
        "How often the Guard re-checks 120 purchases and unknown bank states.",
    ),
    (
        "guard.max_wait_h",
        "24",
        "A 120 purchase waiting longer than this is cancelled (313 max_wait_exceeded).",
    ),
    (
        "payments.test_rec_id",
        "rec_test_4417",
        "MockTBC's built-in test card; demo companies, mock payments only.",
    ),
)


def _app_role() -> str:
    role = os.environ.get("DB_APP_ROLE", "trustzenix_app")
    if not re.fullmatch(r"[a-z_][a-z0-9_]{0,62}", role):
        raise RuntimeError(f"DB_APP_ROLE is not a plain role name: {role!r}")
    return role


def _ts(name: str, nullable: bool = True) -> sa.Column:
    return sa.Column(name, sa.DateTime(timezone=True), nullable=nullable)


def _tenant() -> sa.Column:
    return sa.Column("tenant_id", sa.String(), sa.ForeignKey("tenants.id"), nullable=False, index=True)


def _created(name: str) -> sa.Column:
    return sa.Column(name, sa.DateTime(timezone=True), nullable=False, server_default=sa.text("now()"))


def _tables() -> None:
    op.create_table(
        "payment_transactions",
        sa.Column("id", sa.String(), primary_key=True),
        _tenant(),
        sa.Column("request_id", sa.BigInteger(), sa.ForeignKey("requests.id"), nullable=False, index=True),
        sa.Column("line_no", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("candidate_id", sa.BigInteger(), sa.ForeignKey("candidates.id"), nullable=False),
        sa.Column("profile_code", sa.String(), nullable=False),
        sa.Column("title", sa.String(), nullable=False),
        sa.Column("source", sa.String(), nullable=False),
        sa.Column("external_ref", sa.String(), nullable=False),
        sa.Column("qty", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("amount_minor", sa.BigInteger(), nullable=False),
        sa.Column("currency", sa.String(), nullable=False),
        sa.Column("offer_amount_minor", sa.BigInteger(), nullable=False),
        sa.Column("offer_currency", sa.String(), nullable=False),
        sa.Column("fx_rate", sa.Numeric(18, 6), nullable=True),
        sa.Column("status", sa.Integer(), nullable=False),
        sa.Column("reason", sa.String(), nullable=True),
        _ts("expires_at"),
        _ts("settled_at"),
        _ts("next_check_at"),
        sa.Column("rail", sa.String(), nullable=False),
        sa.Column("bank_pay_id", sa.String(), nullable=True),
        sa.Column("bank_status", sa.String(), nullable=True),
        sa.Column("initiated_by", sa.String(), nullable=False),
        sa.Column("created_by", sa.String(), nullable=True),
        sa.Column("idempotency_key", sa.String(), nullable=False),
        sa.Column("checks_json", JSONB(), nullable=False, server_default="[]"),
        _created("created_at"),
        _created("updated_at"),
        sa.CheckConstraint("status IN (-1, 0, 110, 120, 313)", name="ck_payment_tx_status"),
        sa.CheckConstraint("amount_minor > 0 AND qty > 0", name="ck_payment_tx_positive"),
        sa.UniqueConstraint("tenant_id", "idempotency_key", name="uq_payment_tx_idempotency"),
    )
    op.create_index(  # a candidate is bought once: one live (not cancelled) transaction at a time
        "uq_payment_tx_live_candidate",
        "payment_transactions",
        ["candidate_id"],
        unique=True,
        postgresql_where=sa.text("status <> 313"),
    )
    op.create_index("ix_payment_tx_status", "payment_transactions", ["tenant_id", "status"])
    op.create_table(
        "ledger_entries",
        sa.Column("id", sa.BigInteger(), sa.Identity(), primary_key=True),
        _tenant(),
        sa.Column(
            "transaction_id",
            sa.String(),
            sa.ForeignKey("payment_transactions.id"),
            nullable=False,
            index=True,
        ),
        sa.Column("kind", sa.String(), nullable=False),
        sa.Column("amount_minor", sa.BigInteger(), nullable=False),
        sa.Column("qty", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("tags_json", JSONB(), nullable=False, server_default="{}"),
        _created("at"),
        sa.CheckConstraint("kind IN ('RESERVE', 'RELEASE', 'SETTLE', 'ADJUST')", name="ck_ledger_kind"),
    )
    op.create_table(
        "transaction_audit_logs",
        sa.Column("id", sa.BigInteger(), sa.Identity(), primary_key=True),
        _tenant(),
        sa.Column(
            "transaction_id",
            sa.String(),
            sa.ForeignKey("payment_transactions.id"),
            nullable=False,
            index=True,
        ),
        sa.Column("from_status", sa.Integer(), nullable=True),
        sa.Column("to_status", sa.Integer(), nullable=False),
        sa.Column("event", sa.String(), nullable=False),
        sa.Column("actor_type", sa.String(), nullable=False),
        sa.Column("actor_id", sa.String(), nullable=True),
        sa.Column("data_json", JSONB(), nullable=False, server_default="{}"),
        _created("at"),
    )


def _append_only(table: str) -> None:
    """Rows are never changed; only the demo purge may delete a demo company's rows (as for audit_log)."""
    op.execute(
        f"""
        CREATE OR REPLACE FUNCTION {table}_append_only() RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
            IF TG_OP = 'DELETE' AND current_setting('app.purge_demo', true) = 'on'
               AND EXISTS (SELECT 1 FROM tenants t WHERE t.id = OLD.tenant_id AND t.is_demo) THEN
                RETURN OLD;
            END IF;
            RAISE EXCEPTION '{table} is append-only (% rejected)', TG_OP USING ERRCODE = 'insufficient_privilege';
        END $$
        """
    )


def _security() -> None:
    role = _app_role()
    for table in ("payment_transactions", "ledger_entries", "transaction_audit_logs"):
        op.execute(f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY")
        op.execute(
            f"CREATE POLICY tenant_isolation ON {table} USING (tenant_id = app_tenant()) "
            "WITH CHECK (tenant_id = app_tenant())"
        )
    for table in ("ledger_entries", "transaction_audit_logs"):
        _append_only(table)
        op.execute(
            f"CREATE TRIGGER {table}_append_only BEFORE UPDATE OR DELETE ON {table} "
            f"FOR EACH ROW EXECUTE FUNCTION {table}_append_only()"
        )
    _append_only("request_events")  # replaces 0022's version: the demo purge must be able to clear it
    op.execute(f"GRANT SELECT, INSERT, UPDATE ON payment_transactions TO {role}")
    op.execute(f"GRANT SELECT, INSERT ON ledger_entries, transaction_audit_logs TO {role}")
    op.execute(f"GRANT USAGE ON ALL SEQUENCES IN SCHEMA public TO {role}")


def _data() -> None:
    conn = op.get_bind()
    catalog = json.loads((ROOT / "industries" / "catalog.json").read_text(encoding="utf-8"))
    insert_param = sa.text(
        "INSERT INTO industry_parameters (profile_code, key, value_type, unit, options, path, section, "
        "is_editable, is_locked, sort, default_value) VALUES (:profile, :key, :value_type, :unit, NULL, :path, "
        ":section, :is_editable, :is_locked, :sort, CAST(:default AS jsonb)) "
        "ON CONFLICT (profile_code, key) DO NOTHING"
    )
    for profile in catalog["profiles"]:
        exists = conn.execute(
            sa.text("SELECT 1 FROM industry_profiles WHERE code = :c"), {"c": profile["code"]}
        ).first()
        for p in profile["parameters"]:
            if exists and p["key"] == "industry_24h_limit":
                default = profile["default_settings"]["industry_24h_limit_minor"]
                conn.execute(insert_param, p | {"profile": profile["code"], "default": json.dumps(default)})
    agent = json.loads((ROOT / "journal" / "data" / "agent.json").read_text(encoding="utf-8"))
    cols = (
        "key",
        "section",
        "value_type",
        "unit",
        "min_value",
        "max_value",
        "is_locked",
        "sum_group",
        "label_ka",
        "label_en",
        "hint_ka",
        "hint_en",
        "sort",
    )
    for s in agent["settings"]:
        if s["key"] != "global_24h_limit":
            continue
        row = {c: (str(s[c]) if c in ("min_value", "max_value") and s[c] is not None else s[c]) for c in cols}
        row |= {"default_value": json.dumps(s["default_value"])}
        conn.execute(
            sa.text(
                f"INSERT INTO agent_setting_defs ({', '.join(cols)}, default_value, options) VALUES "
                f"({', '.join(':' + c for c in cols)}, CAST(:default_value AS jsonb), NULL) "
                "ON CONFLICT (key) DO NOTHING"
            ),
            row,
        )
    for key, value, note in SETTINGS:
        conn.execute(
            sa.text(
                "INSERT INTO platform_settings (key, value, note) VALUES (:k, :v, :n) ON CONFLICT (key) DO NOTHING"
            ),
            {"k": key, "v": value, "n": note},
        )


def upgrade() -> None:
    _tables()
    _security()
    _data()


def downgrade() -> None:
    raise RuntimeError("0030 is forward-only")
