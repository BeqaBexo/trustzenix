"""The Limit Engine (spec v2.1 §6): each limit is one data row; one mechanism for every window and scope.

used = settled in the window + every open reservation (§6.3). Order of severity (§6.4): DENY > WAIT (120, the
global limit) > APPROVAL (110). No applicable limit means nothing is allowed (fail closed, §5.1).
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta
from enum import StrEnum
from zoneinfo import ZoneInfo

from control_plane.guard.domain.ledger import Entry, positions


class Scope(StrEnum):
    GLOBAL = "GLOBAL"
    INDUSTRY = "INDUSTRY"
    CATEGORY = "CATEGORY"
    SOURCE = "SOURCE"
    SKU = "SKU"


class Metric(StrEnum):
    AMOUNT = "AMOUNT"  # tetri
    QUANTITY = "QUANTITY"  # pieces


class Window(StrEnum):
    ROLLING_24H = "ROLLING_24H"
    CALENDAR_DAY = "CALENDAR_DAY"
    CALENDAR_MONTH = "CALENDAR_MONTH"
    CALENDAR_YEAR = "CALENDAR_YEAR"
    PER_TRANSACTION = "PER_TRANSACTION"


class OnExceed(StrEnum):
    APPROVAL = "APPROVAL"  # → 110
    WAIT = "WAIT"  # → 120
    DENY = "DENY"


class Outcome(StrEnum):
    WITHIN_LIMITS = "WITHIN_LIMITS"
    APPROVAL = "APPROVAL"
    WAIT = "WAIT"
    DENY = "DENY"


_SEVERITY = {OnExceed.APPROVAL: 1, OnExceed.WAIT: 2, OnExceed.DENY: 3}
_OUTCOME = {OnExceed.APPROVAL: Outcome.APPROVAL, OnExceed.WAIT: Outcome.WAIT, OnExceed.DENY: Outcome.DENY}
_TAG = {Scope.INDUSTRY: "industry", Scope.CATEGORY: "category", Scope.SOURCE: "source", Scope.SKU: "sku"}


@dataclass(frozen=True)
class LimitRule:
    scope: Scope
    scope_ref: str | None  # e.g. "DRESSUP", "SKU-123"; None = the candidate's own (per SKU, per category…)
    metric: Metric
    window: Window
    limit_value: int  # tetri for AMOUNT, pieces for QUANTITY
    on_exceed: OnExceed


@dataclass(frozen=True)
class Candidate:
    """The purchase being checked, already converted to the company's base currency (§6.4)."""

    amount_minor: int
    qty: int
    industry: str
    category: str | None = None
    source: str | None = None
    sku: str | None = None

    def tag(self, scope: Scope) -> str | None:
        return None if scope is Scope.GLOBAL else getattr(self, _TAG[scope])


@dataclass(frozen=True)
class Check:
    rule: LimitRule
    used: int
    amount: int
    limit: int
    window_start: datetime | None
    ok: bool


@dataclass(frozen=True)
class Decision:
    outcome: Outcome
    checks: list[Check]


def _utc(now: datetime) -> datetime:
    if now.tzinfo is None:
        raise ValueError("times must be timezone-aware (UTC)")
    return now


def window_start(window: Window, now: datetime, tz: ZoneInfo) -> datetime | None:
    """The start of the window in UTC; calendar windows begin at the company's local midnight (§1, §6.3)."""
    now = _utc(now)
    if window is Window.PER_TRANSACTION:
        return None
    if window is Window.ROLLING_24H:
        return now - timedelta(hours=24)
    local = now.astimezone(tz).replace(hour=0, minute=0, second=0, microsecond=0)
    if window is Window.CALENDAR_MONTH:
        local = local.replace(day=1)
    elif window is Window.CALENDAR_YEAR:
        local = local.replace(month=1, day=1)
    elif window is not Window.CALENDAR_DAY:
        raise ValueError(f"unknown window {window}")
    return local.astimezone(now.tzinfo)


def applies(rule: LimitRule, candidate: Candidate) -> bool:
    if rule.scope is Scope.GLOBAL:
        return True
    value = candidate.tag(rule.scope)
    return value is not None and (rule.scope_ref is None or rule.scope_ref == value)


def used(rule: LimitRule, ledger: list[Entry], candidate: Candidate, now: datetime, tz: ZoneInfo) -> int:
    """What this rule has already counted for the candidate's scope, in its metric."""
    start = window_start(rule.window, now, tz)
    if start is None:
        return 0
    key = None if rule.scope is Scope.GLOBAL else (rule.scope_ref or candidate.tag(rule.scope))
    total = 0
    for p in positions(ledger):
        if key is not None and p.tags.get(_TAG[rule.scope]) != key:
            continue
        if p.settled_at is not None and p.settled_at < start:
            continue  # settled before the window; open reservations always count
        total += p.amount_minor if rule.metric is Metric.AMOUNT else p.qty
    return total


def check_limits(
    rules: list[LimitRule], ledger: list[Entry], candidate: Candidate, now: datetime, tz: ZoneInfo
) -> Decision:
    """Every applicable limit with its numbers, and the most severe outcome among the ones exceeded."""
    if candidate.amount_minor <= 0 or candidate.qty <= 0:
        raise ValueError("amount and quantity must be positive")
    checks: list[Check] = []
    worst: OnExceed | None = None
    for rule in (r for r in rules if applies(r, candidate)):
        if rule.limit_value < 0:
            raise ValueError("a limit cannot be negative")
        measure = candidate.amount_minor if rule.metric is Metric.AMOUNT else candidate.qty
        spent = used(rule, ledger, candidate, now, tz)
        ok = spent + measure <= rule.limit_value
        checks.append(Check(rule, spent, measure, rule.limit_value, window_start(rule.window, now, tz), ok))
        if not ok and (worst is None or _SEVERITY[rule.on_exceed] > _SEVERITY[worst]):
            worst = rule.on_exceed
    if not checks:
        return Decision(Outcome.DENY, checks)  # no limit set = nothing allowed
    return Decision(Outcome.WITHIN_LIMITS if worst is None else _OUTCOME[worst], checks)


def quantity_room(
    rules: list[LimitRule], ledger: list[Entry], candidate: Candidate, now: datetime, tz: ZoneInfo
) -> int | None:
    """Pieces still allowed by the QUANTITY limits (max_qty_per_sku_24h…); None when there is none (§4.4)."""
    rooms = [
        max(0, r.limit_value - used(r, ledger, candidate, now, tz))
        for r in rules
        if r.metric is Metric.QUANTITY and applies(r, candidate)
    ]
    return min(rooms) if rooms else None
