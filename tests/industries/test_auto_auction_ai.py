"""AUTO_IMPORT / AUTO_AUCTION_AI (spec v2.1 §4.7): the AI value is data, the rule decides."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from pydantic import ValidationError

from control_plane.industries.auto_auction_ai import PROFILE, Offer, Settings, Valuation, approval_deadline
from control_plane.industries.contract import Context

NOW = datetime(2026, 12, 5, 12, 0, tzinfo=UTC)
BASE: dict[str, Any] = {
    "industry_24h_limit_minor": 6_000_000,
    "enabled_markets": ["US_COPART", "CHINA_MARKET"],
    "allowed_makes": ["Toyota", "Honda"],
    "min_year": 2018,
    "min_expected_profit_usd_minor": 150_000,
    "max_bid_per_vehicle_usd_minor": 1_200_000,
}
S = Settings(**BASE)


def lot(**kw: Any) -> Offer:
    data = {
        "lot_id": "C-1",
        "market": "US_COPART",
        "make": "Toyota",
        "year": 2020,
        "primary_damage": "FRONT",
        "title": "SALVAGE",
        "bid_price_usd_minor": 800_000,
        "auction_ends_at": NOW + timedelta(hours=2),
    }
    return Offer(**(data | kw))


def valuation(**kw: Any) -> Valuation:
    data = {
        "ai_estimated_market_value_minor": 1_500_000,
        "ai_estimated_repair_cost_minor": 200_000,
        "shipping_and_customs_est_minor": 200_000,
        "ai_risk_score": 30,
        "confidence": "0.85",
        "model_version": "mock-1",
        "computed_at": NOW - timedelta(minutes=5),
    }
    return Valuation(**(data | kw))


def ctx(**kw: Any) -> Context:
    return Context(now=NOW, valuation=valuation(**kw))


def test_buys_when_the_profit_holds() -> None:
    # total = 8000 + 2000 + 2000 × 1.10 = 12 200; profit 2800 ≥ 1500
    decision = PROFILE.evaluate(lot(), S, ctx())
    assert decision.buy
    assert not decision.needs_human


@pytest.mark.parametrize(
    ("lot_change", "val_change", "reason"),
    [
        ({"bid_price_usd_minor": 1_000_000}, {}, "profit"),  # profit 800 < 1500
        ({}, {"ai_risk_score": 41}, "risk"),
        ({"primary_damage": "FLOOD"}, {}, "damage"),
        ({"secondary_damage": "FIRE"}, {}, "damage"),  # the secondary damage counts too
        ({"title": "PARTS_ONLY"}, {}, "title"),
        ({"year": 2017}, {}, "year"),
        ({"make": "BMW"}, {}, "make"),
        ({}, {"computed_at": NOW - timedelta(minutes=31)}, "valuation_fresh"),
        ({"sold": True}, {}, "lot_open"),
    ],
)
def test_each_rule_blocks_with_its_reason(lot_change: dict, val_change: dict, reason: str) -> None:
    assert PROFILE.evaluate(lot(**lot_change), S, ctx(**val_change)).reason == reason


def test_low_confidence_goes_to_a_person_instead_of_a_refusal() -> None:
    decision = PROFILE.evaluate(lot(), S, ctx(confidence="0.6"))
    assert decision.buy
    assert decision.needs_human


def test_no_valuation_means_no_bid() -> None:
    assert PROFILE.evaluate(lot(), S, Context(now=NOW)).reason == "valuation_missing"


def test_the_approval_window_shrinks_before_the_auction_ends() -> None:
    assert approval_deadline(NOW, lot()) == NOW + timedelta(minutes=10)
    soon = lot(auction_ends_at=NOW + timedelta(minutes=4))
    assert approval_deadline(NOW, soon) == NOW + timedelta(minutes=4)


def test_a_config_without_a_profit_rule_is_refused() -> None:
    with pytest.raises(ValidationError, match="profit_rule_missing"):
        Settings(**BASE | {"min_expected_profit_usd_minor": None})
