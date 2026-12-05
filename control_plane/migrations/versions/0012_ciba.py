"""US-17 TBC ID CIBA approvals: the bank's backchannel request on the approval

Revision ID: 0012
Revises: 0011
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0012"
down_revision: str | None = "0011"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

TS = sa.DateTime(timezone=True)


def upgrade() -> None:
    op.add_column("approvals", sa.Column("ciba_auth_req_id", sa.String(), nullable=True))
    op.add_column("approvals", sa.Column("ciba_interval_s", sa.Integer(), nullable=True))
    op.add_column("approvals", sa.Column("ciba_next_poll_at", TS, nullable=True))
    op.add_column("approvals", sa.Column("ciba_expires_at", TS, nullable=True))
    op.create_index(
        "ux_approvals_ciba_req", "approvals", ["ciba_auth_req_id"], unique=True,
        postgresql_where=sa.text("ciba_auth_req_id IS NOT NULL"),
    )


def downgrade() -> None:
    op.drop_index("ux_approvals_ciba_req", "approvals")
    for c in ("ciba_expires_at", "ciba_next_poll_at", "ciba_interval_s", "ciba_auth_req_id"):
        op.drop_column("approvals", c)
