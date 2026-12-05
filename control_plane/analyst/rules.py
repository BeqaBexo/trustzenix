"""The rule-based analyst: deterministic, explainable, always available (no key, no network).

Every threshold is a database setting (`analyst.*`, read by the service into `Thresholds`). Every sentence is
a database text: points carry a code and its values, and the screen renders `an.<kind>.<code>`.
"""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from typing import Any

from control_plane.analyst.domain import Assessment, Brief, Recommendation

FACT_KEYS = ("stock", "rating", "discount", "reviews")


@dataclass(frozen=True)
class Thresholds:
    rating_good: Decimal = Decimal("4.0")
    rating_low: Decimal = Decimal("3.0")
    rating_skip: Decimal = Decimal("2.0")
    stock_low: int = 10
    discount_good: Decimal = Decimal("10")
    near_limit_pct: Decimal = Decimal("5")
    buy_from: int = 75
    skip_below: int = 40
    slow_words: tuple[str, ...] = ("month",)
    none_words: tuple[str, ...] = ("no warranty", "no return")


def _dec(value: Any) -> Decimal | None:
    try:
        return Decimal(str(value)) if value not in (None, "") else None
    except InvalidOperation:
        return None


def _pt(code: str, **p: Any) -> dict[str, Any]:
    return {"code": code, "p": {k: str(v) for k, v in p.items()}}


def _none(text: str, t: Thresholds) -> bool:
    low = text.lower()
    return any(w in low for w in t.none_words)


def assess(b: Brief, t: Thresholds) -> Assessment:
    pros: list[dict[str, Any]] = []
    cons: list[dict[str, Any]] = []
    risks: list[dict[str, Any]] = []
    score = b.match_score
    rating, stock = _dec(b.facts.get("rating")), _dec(b.facts.get("stock"))
    discount, reviews = _dec(b.facts.get("discount")), b.facts.get("reviews", 0)
    policies: dict[str, str] = b.facts.get("policies") or {}

    if rating is not None:
        if rating >= t.rating_good:
            pros.append(_pt("pro.rating_high", rating=rating, reviews=reviews))
            score += 8
        elif rating < t.rating_low:
            cons.append(_pt("con.rating_low", rating=rating))
            score -= 15
    if stock is not None:
        if stock < t.stock_low:
            risks.append(_pt("risk.stock_low", stock=stock))
            score -= 5
        else:
            pros.append(_pt("pro.in_stock", stock=stock))
    if discount is not None and discount >= t.discount_good:
        pros.append(_pt("pro.discount", discount=discount.quantize(Decimal(1))))
        score += 5
    if warranty := policies.get("warranty"):
        if _none(warranty, t):
            cons.append(_pt("con.no_warranty"))
            score -= 5
        else:
            pros.append(_pt("pro.warranty", warranty=warranty))
    if (returns := policies.get("returns")) and _none(returns, t):
        risks.append(_pt("risk.no_returns"))
        score -= 5
    if (shipping := policies.get("shipping")) and any(w in shipping.lower() for w in t.slow_words):
        risks.append(_pt("risk.slow_shipping", shipping=shipping))
    min_order = _dec(b.facts.get("min_order"))
    if min_order is not None and b.quantity is not None and min_order > b.quantity:
        risks.append(_pt("risk.min_order", min_order=min_order, quantity=b.quantity))
        score -= 10
    unknown = [c["field"] for c in b.checks if c.get("mark") == "?"]
    if unknown:
        risks.append(_pt("risk.unknown", fields=", ".join(unknown)))
        score -= 5 * len(unknown)
    headroom = _headroom(b)
    if headroom is not None:
        if headroom <= t.near_limit_pct:
            cons.append(_pt("con.near_limit", pct=headroom))
        else:
            pros.append(_pt("pro.under_limit", pct=headroom))
            score += min(10, int(headroom) // 5)

    score = max(0, min(100, score))
    rec = Recommendation.WAIT
    if score < t.skip_below or (rating is not None and rating < t.rating_skip):
        rec = Recommendation.SKIP
    elif score >= t.buy_from and not unknown:
        rec = Recommendation.BUY
    known = sum(1 for k in FACT_KEYS if b.facts.get(k) is not None) + bool(policies)
    confidence = 40 + 12 * known - 10 * len(unknown)
    return Assessment(
        "rules", rec, score, max(5, min(95, confidence)),
        _pt(f"sum.{rec.value}", title=b.title, score=score), pros, cons, risks,
    )  # fmt: skip


def _headroom(b: Brief) -> Decimal | None:
    """How far under the request's price limit the offer is, in percent (same currency on both sides)."""
    limit, price = _dec(b.limit), _dec(b.attrs.get("max_unit_price") or b.attrs.get("budget"))
    if not limit or price is None or limit <= 0:
        return None
    return ((limit - price) * 100 / limit).quantize(Decimal(1))
