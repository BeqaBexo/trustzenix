"""Who is told about what (user request, ADR-0023 item 7): the events a company can be notified about, as data,
and per event the phone numbers and e-mail addresses that receive it (company rows, row-level security).

Revision ID: 0029
Revises: 0028
"""

import json
import os
import re
from collections.abc import Sequence
from pathlib import Path

import sqlalchemy as sa
from alembic import op

revision: str = "0029"
down_revision: str | None = "0028"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

DATA = Path(__file__).resolve().parents[2] / "notify" / "events.json"


def _app_role() -> str:
    role = os.environ.get("DB_APP_ROLE", "trustzenix_app")
    if not re.fullmatch(r"[a-z_][a-z0-9_]{0,62}", role):
        raise RuntimeError(f"DB_APP_ROLE is not a plain role name: {role!r}")
    return role


def upgrade() -> None:
    op.create_table(
        "notification_events",
        sa.Column("code", sa.String(), primary_key=True),
        sa.Column("label_ka", sa.String(), nullable=False),
        sa.Column("label_en", sa.String(), nullable=False),
        sa.Column("sort", sa.Integer(), nullable=False, server_default="0"),
    )
    op.create_table(
        "notification_recipients",
        sa.Column("id", sa.BigInteger(), sa.Identity(), primary_key=True),
        sa.Column("tenant_id", sa.String(), sa.ForeignKey("tenants.id"), nullable=False, index=True),
        sa.Column("event", sa.String(), sa.ForeignKey("notification_events.code"), nullable=False),
        sa.Column("channel", sa.String(), nullable=False),  # sms | email
        sa.Column("address", sa.String(), nullable=False),
        sa.Column("label", sa.String(), nullable=True),
        sa.Column("active", sa.Boolean(), nullable=False, server_default="true"),
        sa.Column("created_by", sa.String(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("now()")),
        sa.UniqueConstraint("tenant_id", "event", "channel", "address", name="uq_notification_recipient"),
    )
    op.execute("ALTER TABLE notification_recipients ENABLE ROW LEVEL SECURITY")
    op.execute(
        "CREATE POLICY tenant_isolation ON notification_recipients USING (tenant_id = app_tenant()) "
        "WITH CHECK (tenant_id = app_tenant())"
    )
    role = _app_role()
    op.execute(f"GRANT SELECT, INSERT, UPDATE, DELETE ON notification_recipients TO {role}")
    op.execute(f"GRANT SELECT ON notification_events TO {role}")
    insert = sa.text("INSERT INTO notification_events (code, label_ka, label_en, sort) VALUES (:code, :label_ka, :label_en, :sort)")
    for e in json.loads(DATA.read_text(encoding="utf-8"))["events"]:
        op.get_bind().execute(insert, e)


def downgrade() -> None:
    raise RuntimeError("0029 is forward-only")
