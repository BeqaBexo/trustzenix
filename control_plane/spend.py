"""Budget accounting. Spent = captured − refunded, plus amounts currently held (a hold reserves budget)."""

from __future__ import annotations

from datetime import datetime

from sqlalchemy import case
from sqlmodel import col, func, select
from sqlmodel.ext.asyncio.session import AsyncSession

from control_plane import clock
from control_plane.models import Payment, SolanaTx
from control_plane.policy.types import SpendState

HELD = ("WaitingConfirm", "pending_bank", "creating", "Processing", "Created", "PaymentCompletionProcessing")
CAPTURED = ("Succeeded", "PartialReturned", "Returned")


def _spent_expr():
    return case(
        (col(Payment.status).in_(HELD), Payment.amount_minor),
        # captured: held − (auto-released remainder + refunds) == amount − returned
        (col(Payment.status).in_(CAPTURED), Payment.amount_minor - Payment.returned_minor),
        else_=0,
    )


async def spent_since(
    s: AsyncSession, since: datetime, *, purposes: tuple[str, ...] = ("purchase", "seed")
) -> int:
    total = (
        await s.exec(
            select(func.coalesce(func.sum(_spent_expr()), 0)).where(
                col(Payment.created_at) >= since, col(Payment.purpose).in_(purposes)
            )
        )
    ).one()
    return int(total)


async def card_spent_since(s: AsyncSession, since: datetime) -> int:
    """Bank daily cap: card payments only (a Solana settlement never touches the card, spec-solana §2.4)."""
    total = (
        await s.exec(
            select(func.coalesce(func.sum(_spent_expr()), 0)).where(
                col(Payment.created_at) >= since, Payment.purpose == "purchase", Payment.provider != "solana"
            )
        )
    ).one()
    return int(total)


async def usdc_spent(s: AsyncSession, mandate_id: str | None) -> int:
    """USDC used under the mandate (R2): confirmed holds minus confirmed returns, in base units."""
    if mandate_id is None:
        return 0
    rows = (
        await s.exec(
            select(
                SolanaTx.kind,
                func.coalesce(func.sum(SolanaTx.amount_base), 0),
                func.coalesce(func.sum(SolanaTx.refund_base), 0),
            )
            .join(Payment, col(Payment.id) == SolanaTx.order_id)
            .where(
                Payment.mandate_id == mandate_id,
                SolanaTx.status == "confirmed",
                col(SolanaTx.kind).in_(("hold", "settle", "refund")),
            )
            .group_by(SolanaTx.kind)
        )
    ).all()
    held = sum(int(a) for k, a, _ in rows if k == "hold")
    returned = sum(int(r) for k, _, r in rows if k in ("settle", "refund"))
    return held - returned


async def spend_state(s: AsyncSession, mandate_id: str | None = None) -> SpendState:
    local = clock.local(clock.now())
    month_start = local.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    day_start = local.replace(hour=0, minute=0, second=0, microsecond=0)
    return SpendState(
        month_spent_minor=await spent_since(s, month_start),
        today_card_minor=await card_spent_since(s, day_start),
        usdc_spent_base=await usdc_spent(s, mandate_id),
    )
