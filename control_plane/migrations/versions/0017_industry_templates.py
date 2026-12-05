"""Spec v2.1 §4, §5.1: each industry profile's ready-made template (default settings, 24-hour industry limit,
source kind) as data, shown on the Industry page and used by the plugins.

Revision ID: 0017
Revises: 0016
"""

import json
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

from control_plane.industries import catalog

revision: str = "0017"
down_revision: str | None = "0016"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "industry_profiles",
        sa.Column("template_json", sa.dialects.postgresql.JSONB(), nullable=False, server_default="{}"),
    )
    update = sa.text("UPDATE industry_profiles SET template_json = CAST(:t AS jsonb) WHERE code = :c")
    for profile in catalog.load()["profiles"]:
        op.get_bind().execute(update, {"t": json.dumps(profile["template_json"]), "c": profile["code"]})


def downgrade() -> None:
    raise RuntimeError("0017 is forward-only")
