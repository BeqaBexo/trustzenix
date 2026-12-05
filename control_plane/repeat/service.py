"""Repeat orders (spec US-16, AP2 v0.2 Human-Not-Present): the owner signs a schedule once; on each slot the
agent runs the same task with the bound card (TPay `execution`). Code keeps it inside the lines:

- the cap may never exceed the mandate's approval threshold (checked on create and again by the policy);
- a cart above the cap becomes an ordinary approval request — the owner is asked, never bypassed;
- a slot is claimed with FOR UPDATE SKIP LOCKED, so two workers never start the same run;
- kill switch, an inactive mandate or a still-open previous run → the slot is skipped and logged.
"""

from __future__ import annotations

import logging
import re
from datetime import datetime, time, timedelta

from sqlmodel import col, select
from sqlmodel.ext.asyncio.session import AsyncSession

from control_plane import clock, db, tenancy
from control_plane.audit import chain
from control_plane.context import AppContext
from control_plane.errors import AppError, not_found
from control_plane.ids import new_id
from control_plane.mandates import service as mandates
from control_plane.models import KillSwitch, Plan, RepeatOrder, Run, Tenant
from control_plane.money import fmt_gel

log = logging.getLogger("repeat")
_HHMM = re.compile(r"^([01]\d|2[0-3]):[0-5]\d$")
OPEN = ("running", "awaiting_owner", "awaiting_approval", "paying", "pending_bank")
MAX_ORDERS = 10


def next_slot(weekdays: list[int], at_time: str, after: datetime) -> datetime:
    """The first scheduled moment strictly after `after`, in Tbilisi time (no DST there; still tz-aware)."""
    hh, mm = (int(x) for x in at_time.split(":"))
    local = clock.local(after)
    for days in range(8):
        day = (local + timedelta(days=days)).date()
        if day.weekday() not in weekdays:
            continue
        slot = datetime.combine(day, time(hh, mm), tzinfo=clock.TBILISI)
        if slot > local:
            return slot
    raise ValueError("no weekday selected")


def _validate(weekdays: list[int], at_time: str, max_total_minor: int, threshold_minor: int) -> list[int]:
    days = sorted(set(weekdays))
    if not days or any(d not in range(7) for d in days):
        raise AppError(422, "repeat_weekdays_invalid", "choose at least one weekday")
    if not _HHMM.match(at_time):
        raise AppError(422, "repeat_time_invalid", "time must be HH:MM")
    if not 0 < max_total_minor <= threshold_minor:
        raise AppError(
            422,
            "repeat_cap_over_threshold",
            f"the cap must be above 0 and at most the approval threshold {fmt_gel(threshold_minor)}",
        )
    return days


def view(o: RepeatOrder, last_status: str | None = None) -> dict:
    return {
        "id": o.id,
        "request": o.request_text,
        "lang": o.lang,
        "weekdays": o.weekdays,
        "at_time": o.at_time,
        "max_total": fmt_gel(o.max_total_minor).replace(" ₾", ""),
        "active": o.active,
        "next_run_at": o.next_run_at.isoformat() if o.next_run_at and o.active else None,
        "last_run_id": o.last_run_id,
        "last_run_at": o.last_run_at.isoformat() if o.last_run_at else None,
        "last_status": last_status,
    }


async def listing(s: AsyncSession) -> list[dict]:
    orders = (await s.exec(select(RepeatOrder).order_by(col(RepeatOrder.created_at)))).all()
    out = []
    for o in orders:
        last = await s.get(Run, o.last_run_id) if o.last_run_id else None
        out.append(view(o, last.status if last else None))
    return out


async def _plan_allows_hnp(s: AsyncSession) -> bool:
    tenant = await s.get(Tenant, tenancy.require())
    plan = await s.get(Plan, tenant.plan_id) if tenant else None
    return bool(plan and plan.limits_json.get("human_not_present"))


async def create(
    s: AsyncSession, request: str, lang: str, weekdays: list[int], at_time: str, max_total_minor: int
) -> RepeatOrder:
    if not await _plan_allows_hnp(s):
        raise AppError(403, "plan_feature", "Human-Not-Present repeat orders are not in your plan")
    terms = mandates.body_of(await mandates.require_active(s)).terms
    days = _validate(weekdays, at_time, max_total_minor, terms.limits.minor("approval_threshold"))
    count = len((await s.exec(select(RepeatOrder.id))).all())
    if count >= MAX_ORDERS:
        raise AppError(409, "repeat_limit", f"at most {MAX_ORDERS} repeat orders")
    order = RepeatOrder(
        id=new_id("rep", 8),
        request_text=request.strip(),
        lang=lang,
        weekdays=days,
        at_time=at_time,
        max_total_minor=max_total_minor,
        next_run_at=next_slot(days, at_time, clock.now()),
    )
    s.add(order)
    await chain.append(
        s,
        "human",
        "repeat.created",
        {
            "id": order.id,
            "weekdays": days,
            "at": at_time,
            "cap": fmt_gel(max_total_minor),
            "request": order.request_text,
        },
    )
    return order


async def set_active(s: AsyncSession, order_id: str, active: bool) -> RepeatOrder:
    order = await s.get(RepeatOrder, order_id)
    if order is None:
        raise not_found("repeat order")
    order.active, order.updated_at = active, clock.now()
    order.next_run_at = next_slot(order.weekdays, order.at_time, clock.now()) if active else None
    await chain.append(s, "human", "repeat.resumed" if active else "repeat.paused", {"id": order_id})
    return order


async def delete(s: AsyncSession, order_id: str) -> None:
    order = await s.get(RepeatOrder, order_id)
    if order is None:
        raise not_found("repeat order")
    await s.delete(order)
    await chain.append(s, "human", "repeat.deleted", {"id": order_id})


async def _claim_due(now: datetime) -> list[tuple[str, str, str, str | None]]:
    """Advance each due order to its next slot in the same transaction that claims it."""
    async with db.session_scope() as s:
        rows = (
            await s.exec(
                select(RepeatOrder)
                .where(RepeatOrder.active, col(RepeatOrder.next_run_at) <= now)
                .with_for_update(skip_locked=True)
            )
        ).all()
        claimed = []
        for o in rows:
            o.next_run_at = next_slot(o.weekdays, o.at_time, now)
            claimed.append((o.id, o.request_text, o.lang, o.last_run_id))
        return claimed


async def _skip_reason(s: AsyncSession, last_run_id: str | None) -> str | None:
    ks = await s.get(KillSwitch, tenancy.require())
    if ks and ks.engaged:
        return "kill_switch"
    if await mandates.active(s) is None:
        return "no_active_mandate"
    last = await s.get(Run, last_run_id) if last_run_id else None
    if last and last.status in OPEN:
        return "previous_run_open"
    return None


async def start(
    ctx: AppContext, order_id: str, request: str, lang: str, last_run_id: str | None
) -> str | None:
    from control_plane.agent.runner import start_run

    async with db.session_scope() as s:
        reason = await _skip_reason(s, last_run_id)
        if reason:
            await chain.append(s, "system", "repeat.skipped", {"id": order_id, "reason": reason})
            return None
    run_id = await start_run(ctx, request, lang=lang, repeat_id=order_id)
    async with db.session_scope() as s:
        order = await s.get(RepeatOrder, order_id)
        if order:
            order.last_run_id, order.last_run_at = run_id, clock.now()
    return run_id


async def run_due(ctx: AppContext, *, wait: bool = False) -> list[str]:
    """Called by the background loop: start every due repeat order once; the runs execute in the background
    (inline with `wait=True`, for tests)."""
    import asyncio

    from control_plane.agent.runner import execute_run

    started = []
    for order_id, request, lang, last in await _claim_due(clock.now()):
        try:
            run_id = await start(ctx, order_id, request, lang, last)
        except Exception:  # one bad order never blocks the others; the slot has already moved on
            log.exception("repeat order %s failed to start", order_id)
            continue
        if run_id is None:
            continue
        started.append(run_id)
        if wait:
            await execute_run(ctx, run_id)
        else:
            task = asyncio.create_task(execute_run(ctx, run_id))
            ctx.background.add(task)
            task.add_done_callback(ctx.background.discard)
    return started


async def run_now(ctx: AppContext, order_id: str) -> str:
    """Owner presses "run now": the same Human-Not-Present path, outside the schedule."""
    async with db.session_scope() as s:
        order = await s.get(RepeatOrder, order_id)
        if order is None:
            raise not_found("repeat order")
        request, lang, last = order.request_text, order.lang, order.last_run_id
    run_id = await start(ctx, order_id, request, lang, last)
    if run_id is None:
        raise AppError(
            409, "repeat_skipped", "the previous run is still open, the kill switch is on, or no mandate"
        )
    return run_id
