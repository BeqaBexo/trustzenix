"""Background reconciler (spec §10.5, §10.6 E3): re-reads unsettled payments, releases overdue holds,
expires stale approvals. Runs every RECONCILE_INTERVAL seconds; each pass is safe to repeat.
"""

from __future__ import annotations

import asyncio
import logging

from sqlmodel import col, select

from control_plane import clock, db, jobs, tenancy
from control_plane.approvals import service as approvals
from control_plane.context import AppContext
from control_plane.models import Payment
from control_plane.payments import service as payments
from control_plane.payments.base import PaymentError

log = logging.getLogger("reconciler")


async def reconcile_once(ctx: AppContext) -> dict[str, int]:
    async with db.session_scope() as s:
        unsettled = [
            (p.id, p.pay_id)
            for p in (
                await s.exec(
                    select(Payment).where(
                        col(Payment.status).in_(payments.UNSETTLED),
                        col(Payment.pay_id).is_not(None),
                        Payment.provider != "solana",
                    )
                )
            ).all()
        ]
        overdue = [
            p.id
            for p in (
                await s.exec(
                    select(Payment).where(
                        Payment.status == "WaitingConfirm",
                        Payment.purpose == "purchase",
                        col(Payment.hold_deadline) < clock.now(),
                    )
                )
            ).all()
        ]
        expired = await approvals.expire_overdue(s)
    rechecked = 0
    for payment_id, pay_id in unsettled:
        try:
            await payments.settle(ctx, payment_id, await ctx.payments.get_status(pay_id))  # type: ignore[arg-type]
            rechecked += 1
        except PaymentError as exc:
            log.info("still unknown %s: %s", pay_id, exc)
    for payment_id in overdue:
        await payments.cancel_hold(ctx, payment_id, reason="delivery_not_confirmed_in_time")
    from control_plane.approvals import ciba
    from control_plane.repeat import service as repeat

    started = await repeat.run_due(ctx)  # US-16 Human-Not-Present repeat orders
    await ciba.poll_pending(ctx)  # US-17 approvals waiting in the bank app
    if ctx.solana is not None:
        from control_plane.rails.solana import ops

        rechecked += await ops.reconcile(ctx)
    return {
        "repeat_runs": len(started),
        "rechecked": rechecked,
        "holds_released": len(overdue),
        "approvals_expired": expired,
    }


async def reconcile_all(ctx: AppContext) -> None:
    """One pass for every company, then the platform-wide Solana escrow check (ADR-0020 §1)."""
    await jobs.each_tenant(lambda: reconcile_once(ctx), "reconcile")
    if ctx.solana is not None:
        from control_plane.rails.solana import ops

        with tenancy.use(None):
            await ops.health(ctx)


async def run_forever(ctx: AppContext) -> None:
    while True:
        try:
            await reconcile_all(ctx)
        except Exception:  # keep the loop alive; each pass is idempotent
            log.exception("reconcile pass failed")
        await asyncio.sleep(ctx.settings.reconcile_interval_s)
