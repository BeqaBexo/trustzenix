"""A company's own industry settings, versioned and append-only (spec v2.1 §5, §10.1 industry_settings): every
save is a new version; nothing is updated or deleted. Row-level security like every company table. Each
industry type keeps its default settings in the database and its field templates gain their settings paths.

Revision ID: 0020
Revises: 0019
"""

import json
import os
import re
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

from control_plane.industries import catalog

revision: str = "0020"
down_revision: str | None = "0019"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def _app_role() -> str:
    role = os.environ.get("DB_APP_ROLE", "trustzenix_app")
    if not re.fullmatch(r"[a-z_][a-z0-9_]{0,62}", role):
        raise RuntimeError(f"DB_APP_ROLE is not a plain role name: {role!r}")
    return role


def upgrade() -> None:
    op.create_table(
        "industry_settings",
        sa.Column("id", sa.BigInteger(), sa.Identity(), primary_key=True),
        sa.Column("tenant_id", sa.String(), sa.ForeignKey("tenants.id"), nullable=False, index=True),
        sa.Column("profile_code", sa.String(), sa.ForeignKey("industry_profiles.code"), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("settings_json", sa.dialects.postgresql.JSONB(), nullable=False),
        sa.Column("created_by", sa.String(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("now()")),
        sa.UniqueConstraint("tenant_id", "profile_code", "version", name="uq_industry_settings_version"),
    )
    op.execute("ALTER TABLE industry_settings ENABLE ROW LEVEL SECURITY")
    op.execute(
        "CREATE POLICY tenant_isolation ON industry_settings "
        "USING (tenant_id = app_tenant()) WITH CHECK (tenant_id = app_tenant())"
    )
    op.execute(f"GRANT SELECT, INSERT ON industry_settings TO {_app_role()}")  # append-only for the app
    op.add_column(
        "industry_profiles",
        sa.Column("default_settings_json", sa.dialects.postgresql.JSONB(), nullable=False, server_default="{}"),
    )
    update = sa.text(
        "UPDATE industry_profiles SET template_json = CAST(:t AS jsonb), default_settings_json = CAST(:d AS jsonb) "
        "WHERE code = :c"
    )
    for p in catalog.load()["profiles"]:
        params = {"t": json.dumps(p["template_json"]), "d": json.dumps(p["default_settings"]), "c": p["code"]}
        op.get_bind().execute(update, params)


def downgrade() -> None:
    raise RuntimeError("0020 is forward-only")
