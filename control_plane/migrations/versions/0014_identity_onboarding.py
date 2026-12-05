"""Sign-up and onboarding (ADR-0021): profile fields, memberships, one-time codes, consents, session stage,
company kind and onboarding data, and a safe purge of expired demo companies.

Revision ID: 0014
Revises: 0013
"""

import os
import re
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0014"
down_revision: str | None = "0013"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

TS = sa.DateTime(timezone=True)


def _users() -> None:
    for name, type_ in (
        ("first_name", sa.String()),
        ("last_name", sa.String()),
        ("phone_e164", sa.String()),
        ("phone_verified_at", TS),
        ("birth_date", sa.Date()),
        ("personal_no_enc", sa.String()),
        ("account_type", sa.String()),
        ("onboarding_done_at", TS),
        ("google_sub", sa.String()),  # the linked Google account (OIDC `sub`); never matched by email alone
    ):
        op.add_column("users", sa.Column(name, type_, nullable=True))
    op.create_unique_constraint("uq_users_google_sub", "users", ["google_sub"])
    op.add_column("users", sa.Column("lang", sa.String(), nullable=False, server_default="ka"))
    op.add_column("users", sa.Column("is_demo", sa.Boolean(), nullable=False, server_default="false"))
    op.add_column("users", sa.Column("onboarding_step", sa.Integer(), nullable=False, server_default="1"))
    op.add_column("users", sa.Column("status", sa.String(), nullable=False, server_default="active"))
    op.alter_column("users", "tenant_id", nullable=True)  # a new account has no company until onboarding
    # One verified phone number = one person (ADR-0021 §6).
    op.create_index(
        "uq_users_verified_phone",
        "users",
        ["phone_e164"],
        unique=True,
        postgresql_where=sa.text("phone_verified_at IS NOT NULL"),
    )


def _tenants() -> None:
    op.add_column("tenants", sa.Column("kind", sa.String(), nullable=False, server_default="company"))
    for name, type_ in (
        ("industry", sa.String()),
        ("size_band", sa.String()),
        ("verified_at", TS),
        ("representative_confirmed_at", TS),
        ("expires_at", TS),
    ):
        op.add_column("tenants", sa.Column(name, type_, nullable=True))
    op.add_column("tenants", sa.Column("is_demo", sa.Boolean(), nullable=False, server_default="false"))
    op.execute("UPDATE tenants SET verified_at = created_at WHERE status = 'verified'")


def _new_tables() -> None:
    op.create_table(
        "memberships",
        sa.Column("user_id", sa.String(), sa.ForeignKey("users.id"), primary_key=True),
        sa.Column("tenant_id", sa.String(), sa.ForeignKey("tenants.id"), primary_key=True),
        sa.Column("job_title", sa.String(), nullable=True),  # profile only: every member is a manager
        sa.Column("status", sa.String(), nullable=False, server_default="active"),
        sa.Column("created_at", TS, nullable=False, server_default=sa.text("now()")),
    )
    op.create_index("ix_memberships_tenant_id", "memberships", ["tenant_id"])
    op.execute(
        "INSERT INTO memberships (user_id, tenant_id) "
        "SELECT id, tenant_id FROM users WHERE tenant_id IS NOT NULL"
    )
    op.create_table(
        "one_time_codes",
        sa.Column("id", sa.BigInteger(), sa.Identity(always=True), primary_key=True),
        sa.Column("user_id", sa.String(), sa.ForeignKey("users.id"), nullable=False, index=True),
        sa.Column("purpose", sa.String(), nullable=False),  # email_verify | phone_verify
        sa.Column("code_hmac", sa.String(), nullable=False),
        sa.Column("target", sa.String(), nullable=True),  # the phone number being verified
        sa.Column("attempts", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("expires_at", TS, nullable=False),
        sa.Column("used_at", TS, nullable=True),
        sa.Column("created_at", TS, nullable=False, server_default=sa.text("now()")),
    )
    op.create_table(
        "consents",
        sa.Column("id", sa.BigInteger(), sa.Identity(always=True), primary_key=True),
        sa.Column("user_id", sa.String(), sa.ForeignKey("users.id"), nullable=False, index=True),
        sa.Column("kind", sa.String(), nullable=False),  # terms | privacy | marketing
        sa.Column("doc_version", sa.String(), nullable=False),
        sa.Column("granted_at", TS, nullable=False),
        sa.Column("withdrawn_at", TS, nullable=True),
        sa.Column("ip", sa.String(), nullable=True),
        sa.Column("user_agent", sa.String(), nullable=True),
    )
    op.add_column("user_sessions", sa.Column("stage", sa.String(), nullable=False, server_default="full"))
    op.execute("UPDATE user_sessions SET stage = 'mfa' WHERE mfa_pending")


def _demo_purge() -> None:
    """Expired demo companies are deleted whole. Their audit rows are the one thing the append-only
    trigger lets go, and only inside `purge_expired_demos()` (a transaction-local flag, and the company must be
    a demo).
    """
    op.execute(
        """
        CREATE OR REPLACE FUNCTION audit_log_append_only() RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
            IF TG_OP = 'DELETE' AND current_setting('app.purge_demo', true) = 'on'
               AND EXISTS (SELECT 1 FROM tenants t WHERE t.id = OLD.tenant_id AND t.is_demo) THEN
                RETURN OLD;
            END IF;
            RAISE EXCEPTION 'audit_log is append-only (% rejected)', TG_OP
                USING ERRCODE = 'insufficient_privilege';
        END $$;
        """
    )
    op.execute(
        """
        CREATE FUNCTION purge_expired_demos(at timestamptz DEFAULT now()) RETURNS integer
        LANGUAGE plpgsql SECURITY DEFINER SET search_path = public, pg_temp AS $$
        DECLARE
            victims text[];
            people text[];
            pending text[];
            blocked text[];
            tbl text;
            pass integer := 0;
        BEGIN
            SELECT coalesce(array_agg(id), '{}') INTO victims
              FROM tenants WHERE is_demo AND expires_at < least(at, now() + interval '2 days');
            IF cardinality(victims) = 0 THEN
                RETURN 0;
            END IF;
            PERFORM set_config('app.purge_demo', 'on', true);
            SELECT array_agg(c.table_name::text) INTO pending
              FROM information_schema.columns c
              JOIN information_schema.tables t
                ON t.table_name = c.table_name AND t.table_schema = c.table_schema
             WHERE c.table_schema = 'public' AND c.column_name = 'tenant_id' AND t.table_type = 'BASE TABLE'
               AND c.table_name NOT IN ('users', 'memberships', 'tenants');
            -- Table by table; one still referenced waits for the next pass (no FK order needed).
            WHILE cardinality(pending) > 0 LOOP
                pass := pass + 1;
                IF pass > 30 THEN
                    RAISE EXCEPTION 'demo purge could not clear: %', pending;
                END IF;
                blocked := '{}';
                FOREACH tbl IN ARRAY pending LOOP
                    BEGIN
                        EXECUTE format('DELETE FROM %I WHERE tenant_id = ANY($1)', tbl) USING victims;
                    EXCEPTION WHEN foreign_key_violation THEN
                        blocked := blocked || tbl;
                    END;
                END LOOP;
                pending := blocked;
            END LOOP;
            DELETE FROM memberships WHERE tenant_id = ANY(victims);
            SELECT coalesce(array_agg(id), '{}') INTO people
              FROM users WHERE is_demo AND tenant_id = ANY(victims);
            DELETE FROM user_sessions WHERE user_id = ANY(people);
            DELETE FROM one_time_codes WHERE user_id = ANY(people);
            DELETE FROM consents WHERE user_id = ANY(people);
            DELETE FROM recovery_codes WHERE user_id = ANY(people);
            DELETE FROM users WHERE id = ANY(people);
            DELETE FROM tenants WHERE id = ANY(victims);
            PERFORM set_config('app.purge_demo', 'off', true);
            RETURN cardinality(victims);
        END $$;
        """
    )
    op.execute("REVOKE ALL ON FUNCTION purge_expired_demos(timestamptz) FROM PUBLIC")


def _app_role() -> str:
    role = os.environ.get("DB_APP_ROLE", "trustzenix_app")
    if not re.fullmatch(r"[a-z_][a-z0-9_]{0,62}", role):
        raise RuntimeError(f"DB_APP_ROLE is not a plain role name: {role!r}")
    return role


def _grants() -> None:
    role = _app_role()
    op.execute(f"GRANT SELECT, INSERT, UPDATE, DELETE ON memberships, one_time_codes, consents TO {role}")
    op.execute(f"GRANT EXECUTE ON FUNCTION purge_expired_demos(timestamptz) TO {role}")


def upgrade() -> None:
    _users()
    _tenants()
    _new_tables()
    _demo_purge()
    _grants()


def downgrade() -> None:
    raise NotImplementedError("0014 is one-way: restore the pre-upgrade pg_dump to go back")
