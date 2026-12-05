"""Spec v2.1 §6: one Limit Engine for every window, scope and metric; used = settled + open reservations."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

import pytest

from control_plane.guard.domain.ledger import Entry, Kind
from control_plane.guard.domain.limits import (
    Candidate,
    LimitRule,
    Metric,
    OnExceed,
    Outcome,
    Scope,
    Window,
    check_limits,
    quantity_room,
    used,
    window_start,
)

TBILISI = ZoneInfo("Asia/Tbilisi")  # UTC+4, no DST
NOW = datetime(2026, 12, 5, 9, 0, tzinfo=UTC)  # 13:00 in Tbilisi
GEL = 100  # tetri


def rule(
    scope: Scope,
    limit: int,
    on: OnExceed,
    window: Window = Window.ROLLING_24H,
    ref: str | None = None,
    metric: Metric = Metric.AMOUNT,
) -> LimitRule:
    return LimitRule(
        scope=scope, scope_ref=ref, metric=metric, window=window, limit_value=limit, on_exceed=on
    )


def buy(amount_gel: int, *, qty: int = 1, sku: str = "SKU-1") -> Candidate:
    return Candidate(
        amount_minor=amount_gel * GEL, qty=qty, industry="DRESSUP", category="shoes", source="A", sku=sku
    )


def settled(tx: str, amount_gel: int, hours_ago: float, *, qty: int = 1, sku: str = "SKU-1") -> list[Entry]:
    at = NOW - timedelta(hours=hours_ago)
    tags = {"industry": "DRESSUP", "category": "shoes", "source": "A", "sku": sku}
    return [
        Entry(tx, Kind.RESERVE, amount_gel * GEL, qty, at, tags),
        Entry(tx, Kind.SETTLE, amount_gel * GEL, qty, at, tags),
    ]


def reserved(tx: str, amount_gel: int, hours_ago: float) -> list[Entry]:
    tags = {"industry": "DRESSUP", "category": "shoes", "source": "A", "sku": "SKU-1"}
    return [Entry(tx, Kind.RESERVE, amount_gel * GEL, 1, NOW - timedelta(hours=hours_ago), tags)]


# ── windows ────────────────────────────────────────────────────────────────────────────────────────────
def test_windows_start_in_the_companys_calendar() -> None:
    assert window_start(Window.ROLLING_24H, NOW, TBILISI) == NOW - timedelta(hours=24)
    assert window_start(Window.CALENDAR_DAY, NOW, TBILISI) == datetime(2026, 12, 4, 20, 0, tzinfo=UTC)
    assert window_start(Window.CALENDAR_MONTH, NOW, TBILISI) == datetime(2026, 11, 30, 20, 0, tzinfo=UTC)
    assert window_start(Window.CALENDAR_YEAR, NOW, TBILISI) == datetime(2025, 12, 31, 20, 0, tzinfo=UTC)
    assert window_start(Window.PER_TRANSACTION, NOW, TBILISI) is None


def test_a_calendar_day_follows_tbilisi_midnight_not_utc() -> None:
    late = datetime(2026, 12, 4, 21, 30, tzinfo=UTC)  # 01:30 on the 5th in Tbilisi
    assert window_start(Window.CALENDAR_DAY, late, TBILISI) == datetime(2026, 12, 4, 20, 0, tzinfo=UTC)


def test_naive_times_are_refused() -> None:
    with pytest.raises(ValueError, match="timezone-aware"):
        window_start(Window.ROLLING_24H, datetime(2026, 12, 5, 9, 0), TBILISI)


# ── used amount (§6.3) ─────────────────────────────────────────────────────────────────────────────────
def test_used_counts_settled_in_the_window_and_every_open_reservation() -> None:
    ledger = [
        *settled("t1", 1000, hours_ago=2),
        *settled("t2", 500, hours_ago=30),  # outside the rolling 24 h
        *reserved("t3", 300, hours_ago=40),  # a 110 still open counts, however old
        *reserved("t4", 200, hours_ago=1),
        Entry("t4", Kind.RELEASE, 200 * GEL, 1, NOW, {}),  # 313: released, not counted
    ]
    r = rule(Scope.GLOBAL, 10_000 * GEL, OnExceed.WAIT)
    assert used(r, ledger, buy(1), NOW, TBILISI) == 1300 * GEL


def test_a_partial_capture_counts_what_was_taken() -> None:
    ledger = [
        *settled("t1", 1000, hours_ago=1),
        Entry("t1", Kind.ADJUST, -250 * GEL, 0, NOW, {"industry": "DRESSUP"}),
    ]
    assert used(rule(Scope.GLOBAL, 1, OnExceed.WAIT), ledger, buy(1), NOW, TBILISI) == 750 * GEL


def test_scopes_only_count_their_own_purchases() -> None:
    ledger = [*settled("a", 400, 1, sku="SKU-1"), *settled("b", 600, 1, sku="SKU-2")]
    sku_rule = rule(Scope.SKU, 10_000, OnExceed.APPROVAL, ref="SKU-1")
    assert used(sku_rule, ledger, buy(1, sku="SKU-1"), NOW, TBILISI) == 400 * GEL


# ── decisions (§6.4, §7) ───────────────────────────────────────────────────────────────────────────────
RULES = [
    rule(Scope.GLOBAL, 20_000 * GEL, OnExceed.WAIT),
    rule(Scope.INDUSTRY, 5_000 * GEL, OnExceed.APPROVAL, ref="DRESSUP"),
    rule(Scope.GLOBAL, 1_500 * GEL, OnExceed.APPROVAL, window=Window.PER_TRANSACTION),
    rule(Scope.GLOBAL, 50_000 * GEL, OnExceed.DENY, window=Window.CALENDAR_MONTH),
]


@pytest.mark.parametrize(
    ("spent", "amount", "outcome"),
    [
        (4_000, 999, Outcome.WITHIN_LIMITS),  # below
        (4_000, 1_000, Outcome.WITHIN_LIMITS),  # exactly at the industry limit
        (4_000, 1_001, Outcome.APPROVAL),  # 1 GEL above → 110
        (0, 1_501, Outcome.APPROVAL),  # one transaction over its cap → 110
    ],
)
def test_industry_and_transaction_limits_ask_for_approval(spent: int, amount: int, outcome: Outcome) -> None:
    ledger = settled("old", spent, hours_ago=3) if spent else []
    assert check_limits(RULES, ledger, buy(amount), NOW, TBILISI).outcome == outcome


def test_the_global_limit_waits_and_wins_over_approval() -> None:
    ledger = [e for i in range(19) for e in settled(f"t{i}", 1_000, hours_ago=1)]  # 19 000 GEL in 24 h
    decision = check_limits(RULES, ledger, buy(1_200), NOW, TBILISI)
    assert decision.outcome == Outcome.WAIT  # 120 beats the industry's 110


def test_deny_rules_come_first() -> None:
    ledger = [e for i in range(50) for e in settled(f"m{i}", 1_000, hours_ago=48)]  # 50 000 this month
    decision = check_limits(RULES, ledger, buy(1), NOW, TBILISI)
    assert decision.outcome == Outcome.DENY


def test_every_check_is_explained_with_numbers() -> None:
    decision = check_limits(RULES, settled("old", 4_820, 1), buy(750), NOW, TBILISI)
    industry = next(c for c in decision.checks if c.rule.scope == Scope.INDUSTRY)
    assert (industry.used, industry.amount, industry.limit, industry.ok) == (482_000, 75_000, 500_000, False)
    assert industry.window_start == NOW - timedelta(hours=24)
    assert len(decision.checks) == len(RULES)


def test_no_rules_means_nothing_is_allowed() -> None:
    assert check_limits([], [], buy(1), NOW, TBILISI).outcome == Outcome.DENY  # fail closed (§5.1)


def test_bad_amounts_are_refused() -> None:
    with pytest.raises(ValueError, match="positive"):
        check_limits(RULES, [], buy(0), NOW, TBILISI)


# ── quantity (§4.4, §6.1 metric=QUANTITY) ──────────────────────────────────────────────────────────────
def test_quantity_room_is_what_is_left_of_the_sku_limit() -> None:
    qty_rule = rule(Scope.SKU, 6, OnExceed.DENY, ref="SKU-1", metric=Metric.QUANTITY)
    ledger = settled("a", 300, 2, qty=4)
    assert quantity_room([qty_rule], ledger, buy(1), NOW, TBILISI) == 2
    assert quantity_room([qty_rule], [*ledger, *settled("b", 150, 1, qty=2)], buy(1), NOW, TBILISI) == 0
    assert quantity_room([], ledger, buy(1), NOW, TBILISI) is None  # no quantity rule: no cap
