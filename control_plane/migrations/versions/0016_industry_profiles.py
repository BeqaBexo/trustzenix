"""Spec v2.1 phase 1 (ADR-0022): industry profiles, the demo-company list, and per-company currency, time zone and
industry profile.

Revision ID: 0016
Revises: 0015
"""

import os
import re
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

from control_plane.industries import catalog

revision: str = "0016"
down_revision: str | None = "0015"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

JSONB = sa.dialects.postgresql.JSONB


def _app_role() -> str:
    role = os.environ.get("DB_APP_ROLE", "trustzenix_app")
    if not re.fullmatch(r"[a-z_][a-z0-9_]{0,62}", role):
        raise RuntimeError(f"DB_APP_ROLE is not a plain role name: {role!r}")
    return role


def upgrade() -> None:
    op.create_table(
        "industry_profiles",  # platform table: code-level plugins registered as data
        sa.Column("code", sa.String(), primary_key=True),
        sa.Column("version", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("lifecycle", sa.String(), nullable=False),
        sa.Column("name_ka", sa.String(), nullable=False),
        sa.Column("name_en", sa.String(), nullable=False),
        sa.Column("attribute_schema_json", JSONB(), nullable=False, server_default="{}"),
        sa.Column("rule_schema_json", JSONB(), nullable=False, server_default="{}"),
    )
    op.create_table(
        "demo_companies",  # what a demo visitor gets, one company per row
        sa.Column("key", sa.String(), primary_key=True),
        sa.Column("profile_code", sa.String(), sa.ForeignKey("industry_profiles.code"), nullable=False),
        sa.Column("business", sa.String(), nullable=False),
        sa.Column("business_ka", sa.String(), nullable=False),
        sa.Column("website", sa.String(), nullable=True),
        sa.Column("base_currency", sa.String(3), nullable=False, server_default="GEL"),
        sa.Column("sort", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("active", sa.Boolean(), nullable=False, server_default="true"),
    )
    op.add_column("tenants", sa.Column("profile_code", sa.String(), sa.ForeignKey("industry_profiles.code")))
    op.add_column("tenants", sa.Column("base_currency", sa.String(3), nullable=False, server_default="GEL"))
    op.add_column("tenants", sa.Column("timezone", sa.String(), nullable=False, server_default="Asia/Tbilisi"))
    op.add_column("tenants", sa.Column("website", sa.String()))
    op.add_column("tenants", sa.Column("demo_key", sa.String()))
    data = catalog.load()
    op.bulk_insert(
        sa.table(
            "industry_profiles", *(sa.column(c) for c in ("code", "lifecycle", "name_ka", "name_en"))
        ),
        [{k: p[k] for k in ("code", "lifecycle", "name_ka", "name_en")} for p in data["profiles"]],
    )
    op.bulk_insert(
        sa.table(
            "demo_companies",
            *(sa.column(c) for c in ("key", "profile_code", "business", "business_ka", "website", "base_currency", "sort")),
        ),
        [{k: c[k] for k in ("key", "profile_code", "business", "business_ka", "website", "base_currency", "sort")}
         for c in data["demo_companies"]],
    )
    role = _app_role()
    op.execute(f"GRANT SELECT ON industry_profiles, demo_companies TO {role}")


def downgrade() -> None:
    raise RuntimeError("0016 is forward-only")
