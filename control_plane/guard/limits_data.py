"""The limits as data for one transaction (ADR-0024) and the ledger the pure Limit Engine reads."""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any

from sqlmodel import col, select
from sqlmodel.ext.asyncio.session import AsyncSession

from control_plane.guard.domain.ledger import Entry, Kind
from control_plane.guard.domain.limits import (
    Candidate,
    Decision,
    LimitRule,
    Metric,
    OnExceed,
    Scope,
    Window,
)
from control_plane.guard.models import LedgerEntry, PaymentTransaction
from control_plane.industries import service as industry
from control_plane.journal import agent_settings
from control_plane.journal.models import Request
from control_plane.models import IndustryProfile, Tenant

OPEN = (-1, 110)  # statuses whose reservation still counts


async def rules(s: AsyncSession, tenant: Tenant, tx: PaymentTransaction, req: Request) -> list[LimitRule]:
    """Overall 24 h (→ 120), industry 24 h (→ 110) and the request's own budget per purchase (→ 110)."""
    profile = await s.get(IndustryProfile, tx.profile_code)
    if profile is None:
        raise LookupError(f"unknown industry {tx.profile_code}")
    settings = (await industry.current(s, tenant, profile)).settings
    found = [
        LimitRule(
            Scope.GLOBAL,
            None,
            Metric.AMOUNT,
            Window.ROLLING_24H,
            int(await agent_settings.value(s, "global_24h_limit", 0)),
            OnExceed.WAIT,
        ),
        LimitRule(
            Scope.INDUSTRY,
            tx.profile_code,
            Metric.AMOUNT,
            Window.ROLLING_24H,
            int(settings.get("industry_24h_limit_minor", 0)),
            OnExceed.APPROVAL,
        ),
    ]
    budget = _budget_in_base(tx, req)
    if budget is not None:
        found.append(
            LimitRule(
                Scope.INDUSTRY,
                tx.profile_code,
                Metric.AMOUNT,
                Window.PER_TRANSACTION,
                budget,
                OnExceed.APPROVAL,
            )
        )
    return found


def _budget_in_base(tx: PaymentTransaction, req: Request) -> int | None:
    """The request's budget for one purchase, when it can be compared without guessing a rate."""
    if not req.budget_minor or tx.line_no:
        return None
    if req.currency in (None, tx.currency):
        return req.budget_minor * tx.qty
    if req.currency == tx.offer_currency and tx.fx_rate is not None:  # fx_rate: base units per 1 offer unit
        return int(req.budget_minor * tx.fx_rate) * tx.qty
    return None


def candidate(tx: PaymentTransaction) -> Candidate:
    return Candidate(amount_minor=tx.amount_minor, qty=tx.qty, industry=tx.profile_code, source=tx.source)


def tags(tx: PaymentTransaction) -> dict[str, str]:
    return {"industry": tx.profile_code, "source": tx.source}


async def ledger(s: AsyncSession, now: datetime, exclude: str | None = None) -> list[Entry]:
    """Entries of every transaction that can still count: open reservations and payments of the last 24 h."""
    since = now - timedelta(hours=24)
    live = select(PaymentTransaction.id).where(
        col(PaymentTransaction.status).in_(OPEN)
        | ((PaymentTransaction.status == 0) & (col(PaymentTransaction.settled_at) >= since))
    )
    query = select(LedgerEntry).where(col(LedgerEntry.transaction_id).in_(live))
    if exclude:
        query = query.where(LedgerEntry.transaction_id != exclude)
    rows = (await s.exec(query.order_by(col(LedgerEntry.id)))).all()
    return [
        Entry(r.transaction_id, Kind(r.kind), r.amount_minor, r.qty, r.at, dict(r.tags_json)) for r in rows
    ]


def explain(decision: Decision) -> list[dict[str, Any]]:
    """Every limit with its numbers, for the audit log and the screen."""
    return [
        {
            "scope": c.rule.scope.value,
            "window": c.rule.window.value,
            "on_exceed": c.rule.on_exceed.value,
            "used": c.used,
            "amount": c.amount,
            "limit": c.limit,
            "ok": c.ok,
        }
        for c in decision.checks
    ]
