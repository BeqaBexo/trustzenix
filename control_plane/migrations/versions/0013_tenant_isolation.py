"""Many companies (ADR-0020 §1): tenant_id on every company table, Row-Level Security, an app role without
ownership, company (KYB) fields, per-company audit chain, kill switch and idempotency keys.

Runs as the schema owner. The app role (DB_APP_ROLE, default trustzenix_app) must already exist: creating
roles is an infrastructure step (docker init script, managed-DB console, tests' conftest).

Revision ID: 0013
Revises: 0012
"""

import os
import re
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0013"
down_revision: str | None = "0012"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

# Company-owned rows: tenant_id NOT NULL, visible only to their company.
SCOPED = (
    "mandates", "runs", "run_steps", "intents", "offers", "quarantine_raw", "carts", "policy_decisions",
    "approvals", "approval_links", "payment_tokens", "payments", "deliveries", "refunds", "notifications",
    "receipt_documents", "payment_methods", "repeat_orders", "kill_switch", "idempotency_keys",
    "notification_prefs",
)
# NULL tenant_id = a platform row (shared merchants, platform audit chain, platform Solana transactions).
SHARED = ("merchants", "merchant_catalogs", "audit_log", "solana_txs")
ALREADY_HAVE_COLUMN = ("notification_prefs",)


def _app_role() -> str:
    role = os.environ.get("DB_APP_ROLE", "trustzenix_app")
    if not re.fullmatch(r"[a-z_][a-z0-9_]{0,62}", role):
        raise RuntimeError(f"DB_APP_ROLE is not a plain role name: {role!r}")
    exists = op.get_bind().execute(sa.text("SELECT 1 FROM pg_roles WHERE rolname = :r"), {"r": role}).first()
    if not exists:
        raise RuntimeError(
            f"database role {role!r} is missing: create it first (LOGIN, no superuser, no BYPASSRLS), "
            "see ADR-0020 and README"
        )
    return role


def _only_tenant() -> str | None:
    rows = op.get_bind().execute(sa.text("SELECT id FROM tenants")).all()
    if len(rows) > 1:
        raise RuntimeError("more than one tenant before 0013: assign rows by hand, refusing to guess")
    return rows[0][0] if rows else None


def _tenants_table() -> None:
    for name, type_ in (
        ("slug", sa.String()),
        ("legal_form", sa.String()),
        ("id_code", sa.String()),
        ("legal_address", sa.String()),
        ("phone", sa.String()),
    ):
        op.add_column("tenants", sa.Column(name, type_, nullable=True))
    op.add_column("tenants", sa.Column("vat_payer", sa.Boolean(), nullable=False, server_default="false"))
    op.add_column(
        "tenants", sa.Column("status", sa.String(), nullable=False, server_default="unverified")
    )
    # Companies that existed before were already operating: verified. Slug = id without the prefix.
    op.execute(
        "UPDATE tenants SET status = 'verified', "
        "slug = regexp_replace(regexp_replace(id, '^tenant_', ''), '[^a-z0-9]+', '-', 'g')"
    )
    op.alter_column("tenants", "slug", nullable=False)
    op.create_unique_constraint("uq_tenants_slug", "tenants", ["slug"])
    op.create_index("ix_tenants_id_code", "tenants", ["id_code"])  # not unique: duplicates go to review


def _add_tenant_columns(tenant: str | None) -> None:
    bind = op.get_bind()
    for table in SCOPED + SHARED:
        if table not in ALREADY_HAVE_COLUMN:
            op.add_column(table, sa.Column("tenant_id", sa.String(), nullable=True))
    if tenant is not None:
        op.execute("ALTER TABLE audit_log DISABLE TRIGGER USER")  # one-off backfill of the chain owner
        for table in (*SCOPED, "audit_log", "solana_txs"):
            bind.execute(sa.text(f"UPDATE {table} SET tenant_id = :t WHERE tenant_id IS NULL"), {"t": tenant})
        op.execute("ALTER TABLE audit_log ENABLE TRIGGER USER")
        # CSV-imported merchants belong to the company that imported them; the rest are platform merchants.
        bind.execute(
            sa.text("UPDATE merchant_catalogs SET tenant_id = :t"), {"t": tenant}
        )
        bind.execute(
            sa.text("UPDATE merchants SET tenant_id = :t WHERE id IN (SELECT merchant_id FROM merchant_catalogs)"),
            {"t": tenant},
        )
    for table in SCOPED:
        op.alter_column(table, "tenant_id", nullable=False)
    for table in SCOPED + SHARED:
        op.create_foreign_key(f"fk_{table}_tenant", table, "tenants", ["tenant_id"], ["id"])
        if table not in ("kill_switch", "notification_prefs"):
            op.create_index(f"ix_{table}_tenant_id", table, ["tenant_id"])


def _keys_per_tenant() -> None:
    # Kill switch: one row per company instead of the global row id = 1.
    op.drop_constraint("kill_switch_pkey", "kill_switch", type_="primary")
    op.drop_column("kill_switch", "id")
    op.create_primary_key("kill_switch_pkey", "kill_switch", ["tenant_id"])
    # Idempotency keys are per company.
    op.drop_constraint("idempotency_keys_pkey", "idempotency_keys", type_="primary")
    op.create_primary_key("idempotency_keys_pkey", "idempotency_keys", ["tenant_id", "key", "endpoint"])
    # Audit: one hash chain per company (and a platform chain), seq counts within its chain.
    op.drop_constraint("audit_log_pkey", "audit_log", type_="primary")
    op.execute("ALTER TABLE audit_log ADD COLUMN id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY")
    op.execute("CREATE UNIQUE INDEX uq_audit_chain_seq ON audit_log ((coalesce(tenant_id, '')), seq)")
    # One active mandate per agent *per company*; receipt numbers are unique per company.
    op.drop_index("uq_one_active_mandate_per_agent", "mandates")
    op.create_index(
        "uq_one_active_mandate_per_agent", "mandates", ["tenant_id", "agent_id"], unique=True,
        postgresql_where=sa.text("status = 'active'"),
    )
    op.create_index("uq_receipt_number_per_tenant", "receipt_documents", ["tenant_id", "number"], unique=True)


def _row_level_security() -> None:
    op.execute(
        """
        CREATE FUNCTION app_tenant() RETURNS text LANGUAGE sql STABLE PARALLEL SAFE AS
        $$ SELECT nullif(current_setting('app.tenant_id', true), '') $$
        """
    )
    for table in SCOPED:
        op.execute(f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY")
        op.execute(
            f"CREATE POLICY tenant_isolation ON {table} "
            "USING (tenant_id = app_tenant()) WITH CHECK (tenant_id = app_tenant())"
        )
    for table in ("audit_log", "solana_txs"):  # a company sees its own rows, the platform scope its own
        op.execute(f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY")
        op.execute(
            f"CREATE POLICY tenant_isolation ON {table} USING (tenant_id IS NOT DISTINCT FROM app_tenant()) "
            "WITH CHECK (tenant_id IS NOT DISTINCT FROM app_tenant())"
        )
    for table in ("merchants", "merchant_catalogs"):  # platform merchants are readable by every company
        op.execute(f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY")
        op.execute(
            f"CREATE POLICY read_own_and_platform ON {table} FOR SELECT "
            "USING (tenant_id IS NULL OR tenant_id = app_tenant())"
        )
        for cmd in ("INSERT", "UPDATE", "DELETE"):
            check = "WITH CHECK" if cmd == "INSERT" else "USING"
            extra = " WITH CHECK (tenant_id IS NOT DISTINCT FROM app_tenant())" if cmd == "UPDATE" else ""
            op.execute(
                f"CREATE POLICY write_own_{cmd.lower()} ON {table} FOR {cmd} "
                f"{check} (tenant_id IS NOT DISTINCT FROM app_tenant()){extra}"
            )


def _resolver() -> None:
    """Public entry points (SMS link, bank callback, Telegram, CIBA) know a reference, not the company.

    This narrow SECURITY DEFINER function maps a reference to its company id and nothing else.
    """
    op.execute(
        """
        CREATE FUNCTION tenant_of(kind text, ref text) RETURNS text
        LANGUAGE sql STABLE SECURITY DEFINER SET search_path = public, pg_temp AS $$
            SELECT CASE kind
                WHEN 'approval' THEN (SELECT tenant_id FROM approvals WHERE id = ref)
                WHEN 'approval_link' THEN (SELECT tenant_id FROM approval_links WHERE code_sha256 = ref)
                WHEN 'ciba' THEN (SELECT tenant_id FROM approvals WHERE ciba_auth_req_id = ref)
                WHEN 'payment' THEN (
                    SELECT tenant_id FROM payments WHERE id = ref OR pay_id = ref OR merchant_payment_id = ref
                    LIMIT 1)
                WHEN 'payment_method' THEN (SELECT tenant_id FROM payment_methods WHERE id = ref)
                WHEN 'mandate_binding' THEN (SELECT tenant_id FROM mandates WHERE binding_pay_id = ref LIMIT 1)
            END
        $$
        """
    )
    op.execute("REVOKE ALL ON FUNCTION tenant_of(text, text) FROM PUBLIC")
    # The shared Solana escrow must cover every company's open holds: one number, no rows.
    op.execute(
        """
        CREATE FUNCTION platform_open_holds_base() RETURNS bigint
        LANGUAGE sql STABLE SECURITY DEFINER SET search_path = public, pg_temp AS $$
            SELECT coalesce(sum(t.amount_base), 0)::bigint FROM solana_txs t JOIN payments p ON p.id = t.order_id
            WHERE t.kind = 'hold' AND t.status = 'confirmed' AND p.status = 'WaitingConfirm'
        $$
        """
    )
    op.execute("REVOKE ALL ON FUNCTION platform_open_holds_base() FROM PUBLIC")


def _grants(role: str) -> None:
    op.execute(f"GRANT USAGE ON SCHEMA public TO {role}")
    op.execute(f"GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA public TO {role}")
    op.execute(f"REVOKE INSERT, UPDATE, DELETE ON alembic_version FROM {role}")
    op.execute(f"REVOKE UPDATE, DELETE ON audit_log FROM {role}")  # append-only by privilege, too
    op.execute(f"GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA public TO {role}")
    op.execute(f"GRANT EXECUTE ON FUNCTION app_tenant(), tenant_of(text, text), platform_open_holds_base() TO {role}")
    op.execute(
        f"ALTER DEFAULT PRIVILEGES IN SCHEMA public GRANT SELECT, INSERT, UPDATE, DELETE ON TABLES TO {role}"
    )
    op.execute(f"ALTER DEFAULT PRIVILEGES IN SCHEMA public GRANT USAGE, SELECT ON SEQUENCES TO {role}")


def upgrade() -> None:
    role = _app_role()
    tenant = _only_tenant()
    _tenants_table()
    _add_tenant_columns(tenant)
    _keys_per_tenant()
    _row_level_security()
    _resolver()
    _grants(role)


def downgrade() -> None:
    raise NotImplementedError("0013 is one-way: restore the pre-upgrade pg_dump to go back")
