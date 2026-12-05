"""Excel / CSV import for the journal (Journal spec §10, J6): batches, their rows with per-cell errors, and the
column names a company has confirmed once (remembered for the next file).

Revision ID: 0026
Revises: 0025
"""

import os
import re
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0026"
down_revision: str | None = "0025"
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
        "import_batches",
        sa.Column("id", sa.BigInteger(), sa.Identity(), primary_key=True),
        sa.Column("tenant_id", sa.String(), sa.ForeignKey("tenants.id"), nullable=False, index=True),
        sa.Column("profile_code", sa.String(), nullable=False),
        sa.Column("file_name", sa.String(), nullable=False),
        sa.Column("file_sha256", sa.String(64), nullable=False),
        sa.Column("headers_json", JSONB(), nullable=False, server_default="[]"),
        sa.Column("mapping_json", JSONB(), nullable=False, server_default="{}"),
        sa.Column("rows_total", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("rows_valid", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("rows_skipped", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("status", sa.String(), nullable=False, server_default="UPLOADED"),  # UPLOADED|MAPPED|COMMITTED
        sa.Column("request_ids", JSONB(), nullable=False, server_default="[]"),
        sa.Column("created_by", sa.String(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("now()")),
    )
    op.create_index("ix_import_batches_sha", "import_batches", ["tenant_id", "file_sha256"])
    op.create_table(
        "import_rows",
        sa.Column("id", sa.BigInteger(), sa.Identity(), primary_key=True),
        sa.Column("tenant_id", sa.String(), sa.ForeignKey("tenants.id"), nullable=False),
        sa.Column("batch_id", sa.BigInteger(), sa.ForeignKey("import_batches.id"), nullable=False, index=True),
        sa.Column("row_no", sa.Integer(), nullable=False),
        sa.Column("raw_json", JSONB(), nullable=False),
        sa.Column("normalized_json", JSONB(), nullable=False, server_default="{}"),
        sa.Column("errors_json", JSONB(), nullable=False, server_default="{}"),
        sa.Column("suggestions_json", JSONB(), nullable=False, server_default="{}"),
        sa.UniqueConstraint("batch_id", "row_no", name="uq_import_row"),
    )
    op.create_table(
        "column_mappings",
        sa.Column("id", sa.BigInteger(), sa.Identity(), primary_key=True),
        sa.Column("tenant_id", sa.String(), sa.ForeignKey("tenants.id"), nullable=False),
        sa.Column("profile_code", sa.String(), nullable=False),
        sa.Column("header_alias", sa.String(), nullable=False),
        sa.Column("target", sa.String(), nullable=False),  # field key, or "key:must|prefer|exclude"
        sa.UniqueConstraint("tenant_id", "profile_code", "header_alias", name="uq_column_mapping"),
    )
    role = _app_role()
    for table in ("import_batches", "import_rows", "column_mappings"):
        op.execute(f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY")
        op.execute(
            f"CREATE POLICY tenant_isolation ON {table} USING (tenant_id = app_tenant()) WITH CHECK (tenant_id = app_tenant())"
        )
        op.execute(f"GRANT SELECT, INSERT, UPDATE ON {table} TO {role}")


def downgrade() -> None:
    raise RuntimeError("0026 is forward-only")
