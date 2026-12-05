"""Home alerts (ADR-0010): what needs the owner, ranked by code — never by an LLM.

Each alert names its kind, severity (1 = act now, 2 = soon), a count and the screen that resolves it.
Thresholds come from settings (data, not code).
"""

from __future__ import annotations

from dataclasses import asdict, dataclass
from datetime import datetime, timedelta
from typing import Any

from sqlmodel import col, select
from sqlmodel.ext.asyncio.session import AsyncSession

from control_plane import clock, tenancy
from control_plane.config import Settings
from control_plane.mandates import service as mandates
from control_plane.models import Approval, KillSwitch, Run
from control_plane.spend import spend_state


@dataclass(frozen=True)
class Alert:
    kind: str
    severity: int
    count: int
    route: str
    at: datetime | None = None
    days: int | None = None


async def collect(s: AsyncSession, settings: Settings) -> list[dict[str, Any]]:
    now = clock.now()
    since = now - timedelta(days=settings.alert_window_days)
    found: list[Alert] = []
    found += await _stopped(s)
    found += await _approvals(s)
    found += await _runs(s, since)
    found += await _mandate_and_budget(s, settings, now)
    ranked = sorted(found, key=lambda a: (a.severity, -(a.at or now).timestamp()))
    return [asdict(a) for a in ranked]


async def _stopped(s: AsyncSession) -> list[Alert]:
    ks = await s.get(KillSwitch, tenancy.require())
    return [Alert("agent_stopped", 1, 1, "/", ks.engaged_at)] if ks and ks.engaged else []


async def _approvals(s: AsyncSession) -> list[Alert]:
    q = select(Approval).where(Approval.status == "pending").order_by(col(Approval.created_at))
    pending = (await s.exec(q)).all()
    if not pending:
        return []
    return [Alert("approval", 1, len(pending), f"/purchase/{pending[0].run_id}", pending[0].created_at)]


async def _runs(s: AsyncSession, since: datetime) -> list[Alert]:
    q = select(Run).where(col(Run.updated_at) >= since, col(Run.attack_scenario).is_(None))
    runs = (await s.exec(q.order_by(col(Run.updated_at).desc()))).all()
    out: list[Alert] = []
    for kind, severity, match, screen in (
        ("payment_failed", 1, lambda r: r.status == "payment_failed", "/purchase/"),
        (
            "security_block",
            1,
            lambda r: r.status == "blocked" and (r.blocked_reason or "").startswith("policy:"),
            "/purchase/",
        ),
        ("delivery", 2, lambda r: r.status == "paid_hold", "/delivery/"),
    ):
        hits = [r for r in runs if match(r)]
        if hits:
            out.append(Alert(kind, severity, len(hits), screen + hits[0].id, hits[0].updated_at))
    return out


async def _mandate_and_budget(s: AsyncSession, settings: Settings, now: datetime) -> list[Alert]:
    mandate = await mandates.active(s)
    if mandate is None:
        return [Alert("no_mandate", 1, 1, "/mandate")]
    out: list[Alert] = []
    terms = mandates.body_of(mandate).terms
    days = (terms.valid_until - now).days
    if days <= settings.alert_mandate_days:
        out.append(Alert("mandate_expiring", 2, 1, "/mandate", days=max(days, 0)))
    cap = terms.limits.minor("monthly_cap")
    spent = (await spend_state(s)).month_spent_minor
    if cap and spent * 100 >= cap * settings.alert_budget_pct:
        out.append(Alert("budget_low", 2, 1, "/mandate", days=None))
    return out
