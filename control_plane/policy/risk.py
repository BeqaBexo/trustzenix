"""Risk score 0–100 for risk-based HITL (spec §10.4). Risk ≥ 60 forces approval regardless of amount."""

from __future__ import annotations

from control_plane.money import to_minor
from control_plane.policy.checks import is_night
from control_plane.policy.types import PolicyInput

MANDATORY_APPROVAL_RISK = 60


def risk_score(p: PolicyInput) -> tuple[int, list[str]]:
    factors: list[tuple[bool, int, str]] = [
        (p.merchant_is_new, 20, "new_merchant"),
        (
            to_minor(p.cart.body.total) * 10 > p.mandate.body.terms.limits.minor("monthly_cap") * 3,
            20,
            "over_30pct_budget",
        ),
        (p.binding is not None and p.binding.status == "drift", 25, "binding_drift"),
        (to_minor(p.cart.body.total) != p.cart.search_total_minor, 15, "price_changed"),
        (is_night(p), 10, "night_hours"),
    ]
    hits = [(points, name) for hit, points, name in factors if hit]
    return min(100, sum(points for points, _ in hits)), [name for _, name in hits]
