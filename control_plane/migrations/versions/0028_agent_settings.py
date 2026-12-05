"""AI-agent settings per company and industry (ADR-0023 item 6), all as data: the adapters an industry can
search (sites / APIs), which a company switches on, and the agent's settings as a dictionary of keys
(intensity, ranking weights, behaviour, auto-approval) with company values stored key → value, versioned.

Revision ID: 0028
Revises: 0027
"""

import json
import os
import re
from collections.abc import Sequence
from pathlib import Path

import sqlalchemy as sa
from alembic import op

revision: str = "0028"
down_revision: str | None = "0027"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

JSONB = sa.dialects.postgresql.JSONB
DATA = Path(__file__).resolve().parents[2] / "journal" / "data" / "agent.json"


def _app_role() -> str:
    role = os.environ.get("DB_APP_ROLE", "trustzenix_app")
    if not re.fullmatch(r"[a-z_][a-z0-9_]{0,62}", role):
        raise RuntimeError(f"DB_APP_ROLE is not a plain role name: {role!r}")
    return role


def upgrade() -> None:
    op.create_table(
        "agent_adapters",
        sa.Column("code", sa.String(), primary_key=True),
        sa.Column("profile_code", sa.String(), sa.ForeignKey("industry_profiles.code"), nullable=False),
        sa.Column("name_ka", sa.String(), nullable=False),
        sa.Column("name_en", sa.String(), nullable=False),
        sa.Column("kind", sa.String(), nullable=False),  # api | feed | site
        sa.Column("base_url", sa.String(), nullable=True),
        sa.Column("auth", sa.String(), nullable=False, server_default="none"),  # none | api_key
        sa.Column("active", sa.Boolean(), nullable=False, server_default="true"),
    )
    op.create_table(
        "agent_setting_defs",
        sa.Column("key", sa.String(), primary_key=True),
        sa.Column("section", sa.String(), nullable=False),  # intensity | ranking | behaviour | approval
        sa.Column("value_type", sa.String(), nullable=False),
        sa.Column("default_value", JSONB(), nullable=True),
        sa.Column("unit", sa.String(), nullable=True),
        sa.Column("min_value", sa.String(), nullable=True),
        sa.Column("max_value", sa.String(), nullable=True),
        sa.Column("options", JSONB(), nullable=True),
        sa.Column("is_locked", sa.Boolean(), nullable=False, server_default="false"),
        sa.Column("sum_group", sa.String(), nullable=True),  # values in one group must total 100
        sa.Column("label_ka", sa.String(), nullable=False),
        sa.Column("label_en", sa.String(), nullable=False),
        sa.Column("hint_ka", sa.String(), nullable=False, server_default=""),
        sa.Column("hint_en", sa.String(), nullable=False, server_default=""),
        sa.Column("sort", sa.Integer(), nullable=False, server_default="0"),
    )
    op.create_table(
        "company_adapters",
        sa.Column("id", sa.BigInteger(), sa.Identity(), primary_key=True),
        sa.Column("tenant_id", sa.String(), sa.ForeignKey("tenants.id"), nullable=False, index=True),
        sa.Column("adapter_code", sa.String(), sa.ForeignKey("agent_adapters.code"), nullable=False),
        sa.Column("enabled", sa.Boolean(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("now()")),
        sa.UniqueConstraint("tenant_id", "adapter_code", name="uq_company_adapter"),
    )
    op.create_table(
        "company_agent_values",
        sa.Column("id", sa.BigInteger(), sa.Identity(), primary_key=True),
        sa.Column("tenant_id", sa.String(), sa.ForeignKey("tenants.id"), nullable=False, index=True),
        sa.Column("setting_key", sa.String(), sa.ForeignKey("agent_setting_defs.key"), nullable=False),
        sa.Column("value", JSONB(), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("created_by", sa.String(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("now()")),
        sa.UniqueConstraint("tenant_id", "setting_key", "version", name="uq_agent_value_version"),
    )
    role = _app_role()
    for table in ("company_adapters", "company_agent_values"):
        op.execute(f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY")
        op.execute(
            f"CREATE POLICY tenant_isolation ON {table} USING (tenant_id = app_tenant()) WITH CHECK (tenant_id = app_tenant())"
        )
    op.execute(f"GRANT SELECT, INSERT, UPDATE ON company_adapters TO {role}")
    op.execute(f"GRANT SELECT, INSERT ON company_agent_values TO {role}")  # append-only versions
    op.execute(f"GRANT SELECT ON agent_adapters, agent_setting_defs TO {role}")
    data = json.loads(DATA.read_text(encoding="utf-8"))
    conn = op.get_bind()
    cols = ("code", "profile_code", "name_ka", "name_en", "kind", "base_url", "auth")
    for a in data["adapters"]:
        conn.execute(sa.text(f"INSERT INTO agent_adapters ({', '.join(cols)}) VALUES ({', '.join(':' + c for c in cols)})"), a)
    cols = ("key", "section", "value_type", "unit", "min_value", "max_value", "is_locked", "sum_group", "label_ka", "label_en", "hint_ka", "hint_en", "sort")
    for s in data["settings"]:
        row = {c: (str(s[c]) if c in ("min_value", "max_value") and s[c] is not None else s[c]) for c in cols}
        row |= {"default_value": json.dumps(s["default_value"]), "options": json.dumps(s["options"]) if s["options"] else None}
        conn.execute(
            sa.text(
                f"INSERT INTO agent_setting_defs ({', '.join(cols)}, default_value, options) VALUES "
                f"({', '.join(':' + c for c in cols)}, CAST(:default_value AS jsonb), CAST(:options AS jsonb))"
            ),
            row,
        )


def downgrade() -> None:
    raise RuntimeError("0028 is forward-only")
