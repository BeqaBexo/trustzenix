"""EXTRA_GE / IMPORT_LANDED_COST (spec v2.1 §4.5)."""

from __future__ import annotations

from decimal import Decimal
from typing import Any

import pytest
from pydantic import ValidationError

from control_plane.industries.contract import Context
from control_plane.industries.import_landed_cost import PROFILE, Offer, Settings, landed_cost_minor

PRODUCT = {
    "sku": "IP16",
    "product_name": "iPhone 16",
    "target_landed_cost_minor": 300_000,
    "expected_sale_price_minor": 400_000,
    "weight_kg": "0.5",
    "min_margin_pct": "20",
    "moq": 2,
    "max_qty": 20,
    "max_qty_per_run": 10,
    "max_budget_per_sku_minor": 2_000_000,
}
REGIONS = [
    {"region": "EU", "enabled": True, "shipping_flat_minor": 5_000, "duty_tax_pct": "18", "priority": 1},
    {
        "region": "US",
        "enabled": True,
        "shipping_cost_per_kg_minor": 2_000,
        "duty_tax_pct": "18",
        "priority": 2,
    },
    {"region": "CN", "enabled": False, "shipping_flat_minor": 1_000, "duty_tax_pct": "18", "priority": 3},
]
S = Settings(industry_24h_limit_minor=2_000_000, products=[PRODUCT], regions=REGIONS)
CTX = Context(fx_to_gel={"EUR": Decimal("2.90"), "USD": Decimal("2.70")}, reorder_need=8)


def offer(region: str = "EU", price: int = 80_000, currency: str = "EUR", **kw: Any) -> Offer:
    return Offer(
        **{"sku": "IP16", "region": region, "item_price_minor": price, "currency": currency, "stock": 50} | kw
    )


def test_landed_cost_matches_the_formula() -> None:
    # 800 EUR × 2.90 = 2320; ×1.03 = 2389.60; + 50 shipping; + (2320 + 50) × 18 % = 426.60 → 2866.20 GEL
    assert landed_cost_minor(offer(), S.products[0], S.regions[0], CTX) == 286_620


def test_buys_when_cost_and_margin_hold_and_says_why_not() -> None:
    assert PROFILE.evaluate(offer(), S, CTX).buy  # margin 28.3 %
    assert PROFILE.evaluate(offer(price=90_000), S, CTX).reason == "landed_cost"  # 3220 > 3000
    assert PROFILE.evaluate(offer(sku="OTHER"), S, CTX).reason == "not_whitelisted"
    assert PROFILE.evaluate(offer(region="CN", currency="USD"), S, CTX).reason == "region_disabled"
    assert PROFILE.evaluate(offer(currency="JPY"), S, CTX).reason == "fx_rate_missing"


def test_the_best_margin_wins_then_priority() -> None:
    ranked = PROFILE.score([offer("EU", 80_000), offer("US", 85_000, "USD")], S, CTX)
    assert [s.offer.region for s in ranked] == ["US", "EU"]  # US lands cheaper here


def test_quantity_and_moq() -> None:
    size = PROFILE.size(offer(), S, CTX)
    assert (size.qty, size.amount_minor) == (6, 6 * 286_620)  # budget 20 000 / 2866.20 = 6
    below = PROFILE.size(offer(), S, Context(fx_to_gel=CTX.fx_to_gel, reorder_need=1))
    assert (below.qty, below.reason) == (0, "below_moq")


@pytest.mark.parametrize(
    ("products", "regions", "error"),
    [
        ([PRODUCT | {"moq": 30}], REGIONS, "moq_above_max_qty"),
        ([PRODUCT | {"expected_sale_price_minor": 300_000}], REGIONS, "sale_price_not_above_target"),
        ([PRODUCT | {"max_budget_per_sku_minor": 500_000}], REGIONS, "budget_below_moq"),
        ([PRODUCT, PRODUCT], REGIONS, "duplicate_sku"),
        ([PRODUCT], [r | {"enabled": False} for r in REGIONS], "no_region_enabled"),
        ([PRODUCT], [REGIONS[0], REGIONS[1] | {"priority": 1}], "duplicate_priority"),
        ([PRODUCT | {"weight_kg": None}], REGIONS, "weight_missing"),
    ],
)
def test_a_contradictory_config_is_refused(products: list, regions: list, error: str) -> None:
    with pytest.raises(ValidationError, match=error):
        Settings(industry_24h_limit_minor=2_000_000, products=products, regions=regions)
