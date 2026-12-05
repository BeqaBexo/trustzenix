"""Platform settings editable in the database (ADR-0021 amendment): the test codes that confirm
email and phone on a test installation until real mail/SMS are set up, plus the sign-in code rules.

Revision ID: 0015
Revises: 0014
"""

import os
import re
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0015"
down_revision: str | None = "0014"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def _app_role() -> str:
    role = os.environ.get("DB_APP_ROLE", "trustzenix_app")
    if not re.fullmatch(r"[a-z_][a-z0-9_]{0,62}", role):
        raise RuntimeError(f"DB_APP_ROLE is not a plain role name: {role!r}")
    return role


ROWS = [  # the values in force before this migration (identity/settings.py keeps them as fallbacks)
    ("auth.test_code", "999999", "Confirms email and phone on a test installation (DEMO_MODE + test payments). Empty = off."),
    ("auth.demo_code", "999999", "Second step for demo accounts on a test installation. Empty = off."),
    ("auth.email_code.ttl_min", "15", "Email code lifetime, minutes (1-60)."),
    ("auth.email_code.attempts", "5", "Wrong tries before an email code dies (1-10)."),
    ("auth.email_code.per_hour", "5", "Email codes one person can request per hour (1-20)."),
    ("auth.phone_code.ttl_min", "10", "SMS code lifetime, minutes (1-60)."),
    ("auth.phone_code.attempts", "5", "Wrong tries before an SMS code dies (1-10)."),
    ("auth.phone_code.per_hour", "3", "SMS codes one person can request per hour (1-20)."),
]


def upgrade() -> None:
    op.create_table(
        "platform_settings",
        sa.Column("key", sa.String(), primary_key=True),
        sa.Column("value", sa.String(), nullable=False, server_default=""),
        sa.Column("note", sa.String(), nullable=False, server_default=""),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("now()")),
    )
    op.bulk_insert(
        sa.table("platform_settings", sa.column("key"), sa.column("value"), sa.column("note")),
        [{"key": k, "value": v, "note": n} for k, v, n in ROWS],
    )
    op.execute(f"GRANT SELECT ON platform_settings TO {_app_role()}")  # the app only reads; admins edit in SQL


def downgrade() -> None:
    raise RuntimeError("0015 is forward-only")
