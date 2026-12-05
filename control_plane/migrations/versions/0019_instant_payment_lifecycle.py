"""The user's payment spec (2026-12-05, ADR-0022): within the limits the payment runs at once — no card hold,
no capture later, no deposit refund. Above a limit the transaction stops in 110 (approval by email, 10 minutes)
or 120 (waiting for the global limit), then re-validation. Crypto keeps its separate wallet transfer.

Revision ID: 0019
Revises: 0018
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0019"
down_revision: str | None = "0018"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute(
        "UPDATE industry_profiles SET lifecycle = 'INSTANT_PAY' WHERE lifecycle IN ('HOLD_CAPTURE', 'BID_WIN_PAY')"
    )


def downgrade() -> None:
    raise RuntimeError("0019 is forward-only")
