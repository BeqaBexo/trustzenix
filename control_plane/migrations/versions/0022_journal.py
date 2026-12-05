"""The purchase journal (Journal MVP spec v1.0, phases J1–J2, ADR-0023).

Requests, their revisions, lines and the append-only event log (every change is an event); dictionaries
(shared rows have no company, a company may add its own); shared field definitions reused by every industry;
which industry uses which field and how; per-company field settings. Forms, import templates and validation
all come from these rows — nothing about a field is written in code.

Revision ID: 0022
Revises: 0021
"""

import json
import os
import re
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

from control_plane.journal import data

revision: str = "0022"
down_revision: str | None = "0021"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

JSONB = sa.dialects.postgresql.JSONB
TS = sa.DateTime(timezone=True)


def _app_role() -> str:
    role = os.environ.get("DB_APP_ROLE", "trustzenix_app")
    if not re.fullmatch(r"[a-z_][a-z0-9_]{0,62}", role):
        raise RuntimeError(f"DB_APP_ROLE is not a plain role name: {role!r}")
    return role


def _id() -> sa.Column:
    return sa.Column("id", sa.BigInteger(), sa.Identity(), primary_key=True)


def _tenant(nullable: bool = False) -> sa.Column:
    return sa.Column("tenant_id", sa.String(), sa.ForeignKey("tenants.id"), nullable=nullable, index=True)


def _now(name: str = "created_at") -> sa.Column:
    return sa.Column(name, TS, nullable=False, server_default=sa.text("now()"))


def _tables() -> None:
    op.create_table(
        "requests",
        _id(),
        _tenant(),
        sa.Column("number", sa.String(), nullable=False),
        sa.Column("profile_code", sa.String(), sa.ForeignKey("industry_profiles.code"), nullable=False),
        sa.Column("title", sa.String(), nullable=False),
        sa.Column("status", sa.String(), nullable=False, server_default="DRAFT"),
        sa.Column("revision", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("purchase_mode", sa.String(), nullable=False, server_default="SHOW_ME"),
        sa.Column("priority", sa.Integer(), nullable=False, server_default="2"),  # 1 low … 4 urgent (dictionary)
        sa.Column("need_by", sa.Date(), nullable=True),
        sa.Column("watch_until", TS, nullable=True),
        sa.Column("budget_minor", sa.BigInteger(), nullable=True),
        sa.Column("currency", sa.String(3), nullable=True),
        sa.Column("criteria_json", JSONB(), nullable=False, server_default="{}"),
        sa.Column("created_by", sa.String(), nullable=True),
        _now(),
        _now("updated_at"),
        sa.Column("submitted_at", TS, nullable=True),
        sa.UniqueConstraint("tenant_id", "number", name="uq_request_number"),
    )
    op.create_index("ix_requests_tenant_status", "requests", ["tenant_id", "status"])
    op.create_index("ix_requests_queue", "requests", ["tenant_id", "status", sa.text("priority DESC"), "created_at"])
    op.create_table(
        "request_revisions",
        _id(),
        _tenant(),
        sa.Column("request_id", sa.BigInteger(), sa.ForeignKey("requests.id"), nullable=False),
        sa.Column("revision", sa.Integer(), nullable=False),
        sa.Column("criteria_json", JSONB(), nullable=False),  # the whole request and its lines, as submitted
        sa.Column("created_by", sa.String(), nullable=True),
        _now(),
        sa.UniqueConstraint("request_id", "revision", name="uq_request_revision"),
    )
    op.create_table(
        "request_lines",
        _id(),
        _tenant(),
        sa.Column("request_id", sa.BigInteger(), sa.ForeignKey("requests.id"), nullable=False, index=True),
        sa.Column("revision", sa.Integer(), nullable=False),
        sa.Column("line_no", sa.Integer(), nullable=False),
        sa.Column("criteria_json", JSONB(), nullable=False),
        sa.Column("qty", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("qty_bought", sa.Integer(), nullable=False, server_default="0"),  # the agent fills it as it buys
        sa.Column("unit", sa.String(), nullable=True),
        sa.Column("status", sa.String(), nullable=False, server_default="OPEN"),  # OPEN|FOUND|BOUGHT|SKIPPED
        sa.UniqueConstraint("request_id", "revision", "line_no", name="uq_request_line"),
    )
    op.create_table(
        "request_events",  # the journal itself: append-only
        _id(),
        _tenant(),
        sa.Column("request_id", sa.BigInteger(), sa.ForeignKey("requests.id"), nullable=False, index=True),
        sa.Column("ts", TS, nullable=False, server_default=sa.text("now()")),
        sa.Column("actor_type", sa.String(), nullable=False),  # user | agent | system
        sa.Column("actor_id", sa.String(), nullable=True),
        sa.Column("type", sa.String(), nullable=False),
        sa.Column("data_json", JSONB(), nullable=False, server_default="{}"),
        sa.Column("text_key", sa.String(), nullable=False),  # the readable sentence lives in the locale files
    )
    op.create_table(
        "request_counters",  # per-company request numbers (A-112), taken under a row lock
        sa.Column("tenant_id", sa.String(), sa.ForeignKey("tenants.id"), primary_key=True),
        sa.Column("last_number", sa.Integer(), nullable=False, server_default="0"),
    )
    op.create_table(
        "dictionaries",
        _id(),
        _tenant(nullable=True),  # NULL = shared by every company
        sa.Column("kind", sa.String(), nullable=False),
        sa.Column("code", sa.String(), nullable=False),
        sa.Column("label_ka", sa.String(), nullable=False),
        sa.Column("label_en", sa.String(), nullable=False),
        sa.Column("parent_code", sa.String(), nullable=True),
        sa.Column("active", sa.Boolean(), nullable=False, server_default="true"),
        sa.Column("sort", sa.Integer(), nullable=False, server_default="0"),
    )
    op.execute(
        "CREATE UNIQUE INDEX uq_dictionary_code ON dictionaries (coalesce(tenant_id, ''), kind, code, "
        "coalesce(parent_code, ''))"
    )
    op.create_table(
        "field_definitions",  # a field is described once and reused by every industry that needs it
        _id(),
        sa.Column("key", sa.String(), nullable=False, unique=True),
        sa.Column("value_type", sa.String(), nullable=False),
        sa.Column("dictionary_kind", sa.String(), nullable=True),
        sa.Column("tri_mode", sa.Boolean(), nullable=False, server_default="false"),  # must / prefer / exclude
        sa.Column("label_ka", sa.String(), nullable=False),
        sa.Column("label_en", sa.String(), nullable=False),
        sa.Column("hint_ka", sa.String(), nullable=False, server_default=""),
        sa.Column("hint_en", sa.String(), nullable=False, server_default=""),
        sa.Column("placeholder_ka", sa.String(), nullable=False, server_default=""),
        sa.Column("placeholder_en", sa.String(), nullable=False, server_default=""),
        sa.Column("import_aliases", JSONB(), nullable=False, server_default="[]"),
        sa.Column("created_by", sa.String(), nullable=True),
        _now(),
    )
    op.create_table(
        "industry_fields",  # which industry uses which field, where, and with which bounds
        _id(),
        sa.Column("profile_code", sa.String(), sa.ForeignKey("industry_profiles.code"), nullable=False),
        sa.Column("field_key", sa.String(), sa.ForeignKey("field_definitions.key"), nullable=False),
        sa.Column("scope", sa.String(), nullable=False, server_default="request"),  # request | line
        sa.Column("step", sa.Integer(), nullable=True),  # the wizard step (AUTO_IMPORT)
        sa.Column("required", sa.Boolean(), nullable=False, server_default="false"),
        sa.Column("min_value", sa.String(), nullable=True),
        sa.Column("max_value", sa.String(), nullable=True),
        sa.Column("max_length", sa.Integer(), nullable=True),
        sa.Column("default_json", JSONB(), nullable=True),
        sa.Column("sort", sa.Integer(), nullable=False, server_default="0"),
        sa.UniqueConstraint("profile_code", "scope", "field_key", name="uq_industry_field"),
    )
    op.create_table(
        "field_configs",  # a company's own choices: show or hide, require, default, its own hint
        _id(),
        _tenant(),
        sa.Column("profile_code", sa.String(), nullable=False),
        sa.Column("field_key", sa.String(), sa.ForeignKey("field_definitions.key"), nullable=False),
        sa.Column("visible", sa.Boolean(), nullable=True),
        sa.Column("required", sa.Boolean(), nullable=True),
        sa.Column("default_json", JSONB(), nullable=True),
        sa.Column("hint_ka", sa.String(), nullable=True),
        sa.Column("hint_en", sa.String(), nullable=True),
        sa.UniqueConstraint("tenant_id", "profile_code", "field_key", name="uq_field_config"),
    )


def _security() -> None:
    for table in ("requests", "request_revisions", "request_lines", "request_events", "request_counters", "field_configs"):
        op.execute(f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY")
        op.execute(
            f"CREATE POLICY tenant_isolation ON {table} USING (tenant_id = app_tenant()) WITH CHECK (tenant_id = app_tenant())"
        )
    op.execute("ALTER TABLE dictionaries ENABLE ROW LEVEL SECURITY")
    op.execute(
        "CREATE POLICY read_own_and_shared ON dictionaries FOR SELECT USING (tenant_id IS NULL OR tenant_id = app_tenant())"
    )
    op.execute(  # a company writes its own rows; the platform scope (no company) writes the shared ones
        "CREATE POLICY write_own ON dictionaries FOR ALL USING (tenant_id IS NOT DISTINCT FROM app_tenant()) "
        "WITH CHECK (tenant_id IS NOT DISTINCT FROM app_tenant())"
    )
    op.execute(
        "CREATE FUNCTION request_events_append_only() RETURNS trigger LANGUAGE plpgsql AS $$ BEGIN "
        "RAISE EXCEPTION 'request_events is append-only (% rejected)', TG_OP USING ERRCODE = 'insufficient_privilege'; "
        "END $$"
    )
    op.execute(
        "CREATE TRIGGER request_events_append_only BEFORE UPDATE OR DELETE ON request_events "
        "FOR EACH ROW EXECUTE FUNCTION request_events_append_only()"
    )
    role = _app_role()
    op.execute(f"GRANT SELECT, INSERT, UPDATE ON requests, request_lines, request_counters, field_configs TO {role}")
    op.execute(f"GRANT SELECT, INSERT ON request_revisions, request_events TO {role}")
    op.execute(f"GRANT SELECT, INSERT, UPDATE ON dictionaries TO {role}")
    op.execute(f"GRANT SELECT ON field_definitions, industry_fields TO {role}")
    op.execute(f"GRANT USAGE ON ALL SEQUENCES IN SCHEMA public TO {role}")


def _seed() -> None:
    seed = data.load()
    conn = op.get_bind()
    insert = sa.text(
        "INSERT INTO dictionaries (kind, code, label_ka, label_en, parent_code, sort) "
        "VALUES (:kind, :code, :label_ka, :label_en, :parent_code, :sort)"
    )
    for kind, rows in seed["dictionaries"].items():
        for i, r in enumerate(rows, start=1):
            conn.execute(insert, {"kind": kind, "parent_code": r.get("parent_code"), "sort": i} | r)
    cols = ("key", "value_type", "dictionary_kind", "tri_mode", "label_ka", "label_en", "hint_ka", "hint_en",
            "placeholder_ka", "placeholder_en")
    insert = sa.text(
        f"INSERT INTO field_definitions ({', '.join(cols)}, import_aliases) VALUES "
        f"({', '.join(':' + c for c in cols)}, CAST(:import_aliases AS jsonb))"
    )
    for f in seed["field_definitions"]:
        conn.execute(insert, {c: f.get(c) for c in cols} | {"import_aliases": json.dumps(f["import_aliases"])})
    cols = ("profile_code", "field_key", "scope", "step", "required", "min_value", "max_value", "max_length", "sort")
    insert = sa.text(
        f"INSERT INTO industry_fields ({', '.join(cols)}, default_json) VALUES "
        f"({', '.join(':' + c for c in cols)}, CAST(:default_json AS jsonb))"
    )
    for profile, uses in seed["industry_fields"].items():
        for u in uses:
            row = {c: u.get(c) for c in cols} | {"profile_code": profile, "scope": u.get("scope", "request")}
            row["default_json"] = json.dumps(u["default_json"]) if "default_json" in u else None
            conn.execute(insert, row)
    conn.execute(
        sa.text(
            "INSERT INTO platform_settings (key, value, note) VALUES ('journal.number_prefix', 'A', "
            "'Prefix of journal request numbers (A-112).') ON CONFLICT (key) DO NOTHING"
        )
    )


def upgrade() -> None:
    _tables()
    _security()
    _seed()


def downgrade() -> None:
    raise RuntimeError("0022 is forward-only")
