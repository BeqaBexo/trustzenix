"""tenants.business_ka: the business name is data in both languages, never a hard-coded UI string

Revision ID: 0004
Revises: 0003
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0004"
down_revision: str | None = "0003"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("tenants", sa.Column("business_ka", sa.String(), nullable=True))
    op.execute("UPDATE tenants SET business_ka = 'კაფე „სადარბაზო“' WHERE id = 'tenant_sadarbazo'")


def downgrade() -> None:
    op.drop_column("tenants", "business_ka")
