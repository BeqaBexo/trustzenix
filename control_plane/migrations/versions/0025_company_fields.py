"""Field templates per company (ADR-0023 item 2): a company adds fields to its industry's journal form — reusing
a shared definition the system suggests, or creating its own (seen only by that company). Shared definitions stay
platform rows; company rows carry tenant_id and row-level security.

Revision ID: 0025
Revises: 0024
"""

import os
import re
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0025"
down_revision: str | None = "0024"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def _app_role() -> str:
    role = os.environ.get("DB_APP_ROLE", "trustzenix_app")
    if not re.fullmatch(r"[a-z_][a-z0-9_]{0,62}", role):
        raise RuntimeError(f"DB_APP_ROLE is not a plain role name: {role!r}")
    return role


def upgrade() -> None:
    op.add_column("field_definitions", sa.Column("tenant_id", sa.String(), sa.ForeignKey("tenants.id"), nullable=True))
    op.execute("ALTER TABLE field_definitions ENABLE ROW LEVEL SECURITY")
    op.execute(
        "CREATE POLICY read_own_and_shared ON field_definitions FOR SELECT "
        "USING (tenant_id IS NULL OR tenant_id = app_tenant())"
    )
    op.execute(
        "CREATE POLICY write_own ON field_definitions FOR INSERT WITH CHECK (tenant_id IS NOT DISTINCT FROM app_tenant())"
    )
    op.create_table(
        "company_fields",
        sa.Column("id", sa.BigInteger(), sa.Identity(), primary_key=True),
        sa.Column("tenant_id", sa.String(), sa.ForeignKey("tenants.id"), nullable=False, index=True),
        sa.Column("profile_code", sa.String(), sa.ForeignKey("industry_profiles.code"), nullable=False),
        sa.Column("field_key", sa.String(), sa.ForeignKey("field_definitions.key"), nullable=False),
        sa.Column("scope", sa.String(), nullable=False, server_default="request"),
        sa.Column("step", sa.Integer(), nullable=True),
        sa.Column("required", sa.Boolean(), nullable=False, server_default="false"),
        sa.Column("min_value", sa.String(), nullable=True),
        sa.Column("max_value", sa.String(), nullable=True),
        sa.Column("max_length", sa.Integer(), nullable=True),
        sa.Column("default_json", sa.dialects.postgresql.JSONB(), nullable=True),
        sa.Column("sort", sa.Integer(), nullable=False, server_default="1000"),
        sa.Column("created_by", sa.String(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("now()")),
        sa.UniqueConstraint("tenant_id", "profile_code", "scope", "field_key", name="uq_company_field"),
    )
    op.execute("ALTER TABLE company_fields ENABLE ROW LEVEL SECURITY")
    op.execute(
        "CREATE POLICY tenant_isolation ON company_fields USING (tenant_id = app_tenant()) WITH CHECK (tenant_id = app_tenant())"
    )
    role = _app_role()
    op.execute(f"GRANT INSERT ON field_definitions TO {role}")
    op.execute(f"GRANT SELECT, INSERT, UPDATE, DELETE ON company_fields TO {role}")
    op.execute(f"GRANT DELETE ON field_configs TO {role}")


def downgrade() -> None:
    raise RuntimeError("0025 is forward-only")
