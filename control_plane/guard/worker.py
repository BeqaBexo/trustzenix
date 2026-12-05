"""The Guard's background work (user spec §5.3), one company at a time: 110 timeouts → 313,
120 → re-check when the overall window frees, bank states still open → GET, and the agent's
automatic purchases from the outbox."""

from __future__ import annotations

import asyncio
import logging

from sqlmodel import col, select

from control_plane import clock, db, halt, jobs
from control_plane.audit import chain
from control_plane.context import AppContext
from control_plane.guard import service
from control_plane.journal import agent_settings
from control_plane.journal.models import JournalOutbox

log = logging.getLogger("guard.worker")
AUTO_BUY = "guard.auto_buy"


async def auto_buy(ctx: AppContext) -> int:
    """Purchases the agent asked for (ADR-0024 §1): claimed in one transaction, sent to the Guard after it."""
    async with db.session_scope() as s:
        rows = (
            await s.exec(
                select(JournalOutbox)
                .where(JournalOutbox.topic == AUTO_BUY, col(JournalOutbox.processed_at).is_(None))
                .order_by(col(JournalOutbox.id))
                .limit(20)
                .with_for_update(skip_locked=True)
            )
        ).all()
        stopped = await halt.stopped(s)
        work = []
        for row in rows:
            row.attempts += 1
            row.processed_at = clock.now()
            if stopped:  # the kill switch cancels what the agent queued; a person can still buy by hand
                cancelled = {**row.payload_json, "reason": "kill_switch"}
                await chain.append(s, "system", "guard.auto_buy_cancelled", cancelled)
                continue
            work.append((row.id, int(row.payload_json["candidate_id"])))
        limit = int(await agent_settings.value(s, "auto_buy_max_amount", 0))
    for row_id, candidate_id in work:
        try:
            await service.start(
                ctx, candidate_id, key=f"auto-{row_id}", by="agent", user_id=None, max_minor=limit
            )
        except service.GuardError as exc:  # stays a candidate: a person decides
            log.info("automatic purchase of candidate %s not started: %s", candidate_id, exc.code)
    return len(work)


async def round_for_company(ctx: AppContext) -> int:
    return (
        await service.expire_overdue()
        + await service.release_holds(ctx)
        + await service.retry_waiting(ctx)
        + await service.pending_holds(ctx)
        + await service.ask_bank(ctx)
        + await service.stalled(ctx)
        + await auto_buy(ctx)
    )


async def run_forever(ctx: AppContext) -> None:
    while True:
        interval = 15
        try:
            await jobs.each_tenant(lambda: round_for_company(ctx), "guard")
            async with db.session_scope() as s:
                interval = await service.setting(s, "guard.timeout_interval_s", 15)
        except Exception:  # the loop never dies; the next round tries again
            log.exception("guard round failed")
        await asyncio.sleep(max(1, interval))
