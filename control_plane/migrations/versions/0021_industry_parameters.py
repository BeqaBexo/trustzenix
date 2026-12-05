"""Industry parameters as key/value (user's architecture, ADR-0022): each industry type defines the parameters it
needs in a dictionary (`industry_parameters`); a company's values are key → value rows
(`industry_parameter_values`), append-only and versioned. A new parameter is one dictionary row, not code.
Replaces the JSON-blob `industry_settings` of 0020 (it held only temporary demo saves).

Revision ID: 0021
Revises: 0020
"""

import json
import os
import re
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

from control_plane.industries import catalog, paths

revision: str = "0021"
down_revision: str | None = "0020"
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
        "industry_parameters",  # the dictionary: which parameters an industry type has, and how they look
        sa.Column("id", sa.BigInteger(), sa.Identity(), primary_key=True),
        sa.Column("profile_code", sa.String(), sa.ForeignKey("industry_profiles.code"), nullable=False),
        sa.Column("key", sa.String(), nullable=False),
        sa.Column("value_type", sa.String(), nullable=False),  # money|percent|int|number|list|labels|label|bool
        sa.Column("unit", sa.String(), nullable=True),
        sa.Column("options", JSONB(), nullable=True),
        sa.Column("path", sa.String(), nullable=False),  # where the plugin's settings keep it
        sa.Column("section", sa.String(), nullable=False, server_default="more"),  # main | more
        sa.Column("is_editable", sa.Boolean(), nullable=False, server_default="true"),
        sa.Column("is_locked", sa.Boolean(), nullable=False, server_default="false"),
        sa.Column("sort", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("default_value", JSONB(), nullable=True),
        sa.UniqueConstraint("profile_code", "key", name="uq_industry_parameter_key"),
    )
    op.create_table(
        "industry_parameter_values",  # a company's values: key → value, one row per change
        sa.Column("id", sa.BigInteger(), sa.Identity(), primary_key=True),
        sa.Column("tenant_id", sa.String(), sa.ForeignKey("tenants.id"), nullable=False, index=True),
        sa.Column("profile_code", sa.String(), nullable=False),
        sa.Column("parameter_key", sa.String(), nullable=False),
        sa.Column("value", JSONB(), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("created_by", sa.String(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("now()")),
        sa.ForeignKeyConstraint(
            ["profile_code", "parameter_key"],
            ["industry_parameters.profile_code", "industry_parameters.key"],
            name="fk_parameter_value_key",
        ),
        sa.UniqueConstraint("tenant_id", "profile_code", "parameter_key", "version", name="uq_parameter_value_version"),
    )
    op.execute("ALTER TABLE industry_parameter_values ENABLE ROW LEVEL SECURITY")
    op.execute(
        "CREATE POLICY tenant_isolation ON industry_parameter_values "
        "USING (tenant_id = app_tenant()) WITH CHECK (tenant_id = app_tenant())"
    )
    role = _app_role()
    op.execute(f"GRANT SELECT ON industry_parameters TO {role}")
    op.execute(f"GRANT SELECT, INSERT ON industry_parameter_values TO {role}")  # append-only
    op.drop_table("industry_settings")

    columns = ("key", "value_type", "unit", "options", "path", "section", "is_editable", "is_locked", "sort")
    insert = sa.text(
        "INSERT INTO industry_parameters (profile_code, key, value_type, unit, options, path, section, is_editable, "
        "is_locked, sort, default_value) VALUES (:profile_code, :key, :value_type, :unit, CAST(:options AS jsonb), "
        ":path, :section, :is_editable, :is_locked, :sort, CAST(:default_value AS jsonb))"
    )
    strip = sa.text("UPDATE industry_profiles SET template_json = CAST(:t AS jsonb) WHERE code = :c")
    for profile in catalog.load()["profiles"]:
        for p in profile["parameters"]:
            row = {k: p[k] for k in columns} | {"profile_code": profile["code"]}
            row["options"] = json.dumps(p["options"]) if p["options"] is not None else None
            row["default_value"] = json.dumps(paths.read(profile["default_settings"], p["path"]))
            op.get_bind().execute(insert, row)
        op.get_bind().execute(strip, {"t": json.dumps(profile["template_json"]), "c": profile["code"]})


def downgrade() -> None:
    raise RuntimeError("0021 is forward-only")
