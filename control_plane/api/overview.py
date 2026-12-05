"""Home overview (ADR-0010): one read model for the main screen — no business logic, no writes."""

from __future__ import annotations

from collections import Counter
from datetime import date, datetime, time, timedelta
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Query
from sqlmodel import col, select

from control_plane import alerts, clock, db
from control_plane.api.views import budget, kill_switch_view, run_view
from control_plane.context import get_context
from control_plane.errors import AppError
from control_plane.models import Approval, Run
from control_plane.security import Operator

router = APIRouter(tags=["overview"], dependencies=[Operator])
RECENT = 3  # Home is one screen: fixed-size panels that never grow with data


@router.get("/overview")
async def overview() -> dict[str, Any]:
    local = clock.local(clock.now())
    month_start = local.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    async with db.session_scope() as s:
        recent = (await s.exec(select(Run).order_by(col(Run.created_at).desc()).limit(RECENT))).all()
        month = (await s.exec(select(Run).where(col(Run.created_at) >= month_start))).all()
        pending = (
            await s.exec(
                select(Approval).where(Approval.status == "pending").order_by(col(Approval.created_at))
            )
        ).all()
        purchases = [r for r in recent if not r.attack_scenario]
        latest = await run_view(s, purchases[0]) if purchases else None
        return {
            "budget": await budget(s),
            "agent_stopped": (await kill_switch_view(s))["engaged"],
            "latest_run": latest,
            "alerts": await alerts.collect(s, get_context().settings),
            "pending_approvals": [
                {"approval_id": a.id, "run_id": a.run_id, "expires_at": a.expires_at} for a in pending
            ],
            "month": _stats(month),
            "recent": [
                {
                    "run_id": r.id,
                    "status": r.status,
                    "request": r.request_text,
                    "attack": r.attack_scenario,
                    "created_at": r.created_at,
                    "blocked_reason": r.blocked_reason,
                }
                for r in recent
            ],
        }


def _stats(runs: list[Run]) -> dict[str, int]:
    real = [r for r in runs if not r.attack_scenario]
    status = Counter(r.status for r in real)
    return {
        "purchases": len(real),
        "completed": status["completed"],
        "blocked": status["blocked"],
        "attacks_stopped": sum(1 for r in runs if r.attack_scenario and r.status in ("blocked", "cancelled")),
    }


MAX_RANGE = timedelta(days=366 * 3)


@router.get("/overview/stats")
async def stats(
    period: Literal["month", "year", "range"] = "month",
    start: Annotated[date | None, Query(alias="from")] = None,
    end: Annotated[date | None, Query(alias="to")] = None,
) -> dict[str, Any]:
    """Counts for this month, this year or a custom date range (local Tbilisi days, both ends included)."""
    lo, hi = _bounds(period, start, end)
    async with db.session_scope() as s:
        q = select(Run).where(col(Run.created_at) >= lo, col(Run.created_at) < hi)
        runs = (await s.exec(q)).all()
    return {"period": period, "from": lo.date(), "to": (hi - timedelta(days=1)).date(), **_stats(list(runs))}


def _bounds(period: str, start: date | None, end: date | None) -> tuple[datetime, datetime]:
    today = clock.local(clock.now()).date()
    if period == "month":
        start, end = today.replace(day=1), today
    elif period == "year":
        start, end = today.replace(month=1, day=1), today
    elif start is None or end is None or start > end or end - start > MAX_RANGE:
        raise AppError(422, "invalid_period", "choose a start and end date, at most three years apart")

    def at(d: date) -> datetime:
        return datetime.combine(d, time.min, clock.TBILISI)

    return at(start), at(end) + timedelta(days=1)
