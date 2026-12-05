"""Notification rules (settings screen): the event dictionary says when an event is sent, by which channels,
whether it ignores quiet hours and whether a minimum amount applies; each company keeps one rule per event
(on/off, channels, minimum amount). The old per-company `events_json` becomes rules. Limits of the SMS channel
move from code to platform_settings. Data from notify/events.json.

Revision ID: 0034
Revises: 0033
"""

import json
import os
import re
from collections.abc import Sequence
from pathlib import Path

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision: str = "0034"
down_revision: str | None = "0033"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

DATA = Path(__file__).resolve().parents[2] / "notify" / "events.json"


def _app_role() -> str:
    role = os.environ.get("DB_APP_ROLE", "trustzenix_app")
    if not re.fullmatch(r"[a-z_][a-z0-9_]{0,62}", role):
        raise RuntimeError(f"DB_APP_ROLE is not a plain role name: {role!r}")
    return role


def upgrade() -> None:
    for name, col in (
        ("group_code", sa.Column("group_code", sa.String(), nullable=False, server_default="agent")),
        ("desc_ka", sa.Column("desc_ka", sa.String(), nullable=False, server_default="")),
        ("desc_en", sa.Column("desc_en", sa.String(), nullable=False, server_default="")),
        ("channels", sa.Column("channels", JSONB(), nullable=False, server_default="[]")),
        ("default_channels", sa.Column("default_channels", JSONB(), nullable=False, server_default="[]")),
        ("urgent", sa.Column("urgent", sa.Boolean(), nullable=False, server_default=sa.false())),
        ("amount_based", sa.Column("amount_based", sa.Boolean(), nullable=False, server_default=sa.false())),
    ):
        assert name == col.name
        op.add_column("notification_events", col)
    op.create_table(
        "notification_groups",
        sa.Column("code", sa.String(), primary_key=True),
        sa.Column("name_ka", sa.String(), nullable=False),
        sa.Column("name_en", sa.String(), nullable=False),
        sa.Column("sort", sa.Integer(), nullable=False, server_default="0"),
    )
    op.create_table(
        "notification_rules",
        sa.Column("tenant_id", sa.String(), sa.ForeignKey("tenants.id"), primary_key=True),
        sa.Column("event", sa.String(), sa.ForeignKey("notification_events.code"), primary_key=True),
        sa.Column("enabled", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column("channels", JSONB(), nullable=False, server_default="[]"),
        sa.Column("min_amount_minor", sa.BigInteger(), nullable=True),
        sa.Column("updated_by", sa.String(), nullable=True),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("now()")),
    )
    op.execute("ALTER TABLE notification_rules ENABLE ROW LEVEL SECURITY")
    op.execute(
        "CREATE POLICY tenant_isolation ON notification_rules USING (tenant_id = app_tenant()) "
        "WITH CHECK (tenant_id = app_tenant())"
    )
    role = _app_role()
    op.execute(f"GRANT SELECT, INSERT, UPDATE ON notification_rules TO {role}")
    op.execute(f"GRANT SELECT ON notification_groups TO {role}")
    _seed(op.get_bind())


def _seed(conn: sa.Connection) -> None:
    data = json.loads(DATA.read_text(encoding="utf-8"))
    for g in data["groups"]:
        conn.execute(
            sa.text(
                "INSERT INTO notification_groups (code, name_ka, name_en, sort) "
                "VALUES (:code, :name_ka, :name_en, :sort)"
            ),
            g,
        )
    for e in data["events"]:
        conn.execute(
            sa.text(
                "INSERT INTO notification_events (code, label_ka, label_en, sort, group_code, desc_ka, "
                "desc_en, channels, default_channels, urgent, amount_based) VALUES (:code, :label_ka, "
                ":label_en, :sort, :group_code, :desc_ka, :desc_en, CAST(:channels AS jsonb), "
                "CAST(:default_channels AS jsonb), :urgent, :amount_based) "
                "ON CONFLICT (code) DO UPDATE SET group_code = EXCLUDED.group_code, "
                "desc_ka = EXCLUDED.desc_ka, desc_en = EXCLUDED.desc_en, channels = EXCLUDED.channels, "
                "default_channels = EXCLUDED.default_channels, urgent = EXCLUDED.urgent, "
                "amount_based = EXCLUDED.amount_based"
            ),
            e
            | {"channels": json.dumps(e["channels"]), "default_channels": json.dumps(e["default_channels"])},
        )
    # every company's old choices become rules: an event listed with channels is on with those channels
    # (only the ones the event allows); an event not listed is off
    conn.execute(
        sa.text(
            "INSERT INTO notification_rules (tenant_id, event, enabled, channels) "
            "SELECT p.tenant_id, e.code, "
            "coalesce(jsonb_array_length(p.events_json -> e.code) > 0, false), "
            "coalesce((SELECT jsonb_agg(c) FROM jsonb_array_elements_text(p.events_json -> e.code) AS c "
            "WHERE jsonb_exists(e.channels, c)), '[]'::jsonb) "
            "FROM notification_prefs p CROSS JOIN notification_events e "
            "WHERE jsonb_typeof(p.events_json) = 'object'"
        )
    )
    for key, value, note in data["settings"]:
        conn.execute(
            sa.text(
                "INSERT INTO platform_settings (key, value, note) VALUES (:k, :v, :n) "
                "ON CONFLICT (key) DO NOTHING"
            ),
            {"k": key, "v": value, "n": note},
        )


def downgrade() -> None:
    op.execute("DELETE FROM platform_settings WHERE key LIKE 'notify.%'")
    op.drop_table("notification_rules")
    op.drop_table("notification_groups")
    for name in (
        "amount_based",
        "urgent",
        "default_channels",
        "channels",
        "desc_en",
        "desc_ka",
        "group_code",
    ):
        op.drop_column("notification_events", name)
