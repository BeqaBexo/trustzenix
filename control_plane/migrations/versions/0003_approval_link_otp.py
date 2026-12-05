"""approval_links.otp_sha256: step-up OTP for risky approvals opened from an SMS link (spec §13.3)

Revision ID: 0003
Revises: 0002
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0003"
down_revision: str | None = "0002"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("approval_links", sa.Column("otp_sha256", sa.String(), nullable=True))


def downgrade() -> None:
    op.drop_column("approval_links", "otp_sha256")
