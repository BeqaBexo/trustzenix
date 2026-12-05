"""DRESSUP / FASHION_DISCOUNT (spec v2.1 §4.4)."""

from __future__ import annotations

from typing import Any

import pytest
from pydantic import ValidationError

from control_plane.guard.domain.status import Revalidation
from control_plane.industries.contract import Context, Size
from control_plane.industries.fashion_discount import PROFILE, Offer, Settings

BASE: dict[str, Any] = {
    "industry_24h_limit_minor": 500_000,
    "allowed_brands": ["Nike", "Adidas"],
    "allowed_categories": ["shoes"],
    "min_discount_pct": "25",
    "deep_discount_pct": "40",
    "allowed_sizes": ["40", "41", "42"],
    "default_qty": 3,
    "max_qty_per_sku": 6,
    "max_qty_per_order": 10,
    "max_qty_per_sku_24h": 12,
    "max_order_amount_minor": 150_000,
}
S = Settings(**BASE)


def offer(price: int = 18_900, ref: int = 30_000, **kw: Any) -> Offer:
    data = {
        "sku": "N-42",
        "brand": "Nike",
        "category": "shoes",
        "size": "42",
        "price_minor": price,
        "reference_price_minor": ref,
        "stock": 20,
        "is_new": True,
        "original": True,
        "defect": False,
    }
    return Offer(**(data | kw))


@pytest.mark.parametrize(
    ("price", "buy"), [(22_400, True), (22_500, True), (22_600, False)]
)  # 25.33 / 25 / 24.67 %
def test_the_discount_threshold(price: int, buy: bool) -> None:
    decision = PROFILE.evaluate(offer(price=price), S, Context())
    assert decision.buy is buy
    assert decision.reason == (None if buy else "price")


@pytest.mark.parametrize(
    ("change", "reason"),
    [
        ({"brand": "Puma"}, "brand"),
        ({"size": "39"}, "size"),
        ({"defect": True}, "condition"),
        ({"stock": 0}, "stock"),
    ],
)
def test_each_condition_blocks_with_its_reason(change: dict, reason: str) -> None:
    assert PROFILE.evaluate(offer(**change), S, Context()).reason == reason


def test_a_price_cap_alone_is_enough() -> None:
    s = Settings(**BASE | {"min_discount_pct": None, "max_unit_price_minor": 20_000})
    assert PROFILE.evaluate(offer(price=19_000, ref=19_500), s, Context()).buy


def test_quantity_follows_the_formula() -> None:
    assert PROFILE.size(offer(price=21_000), S, Context()).qty == 3  # 30 %: default quantity
    deep = PROFILE.size(offer(price=15_000), S, Context())  # 50 %: max_qty_per_sku, capped by the amount
    assert (deep.qty, deep.amount_minor) == (6, 90_000)
    assert PROFILE.size(offer(price=15_000), S, Context(bought_sku_24h=10)).qty == 2  # 12 − 10 left today
    assert PROFILE.size(offer(price=15_000, stock=1), S, Context()).qty == 1
    zero = PROFILE.size(offer(price=15_000), S, Context(bought_sku_24h=12))
    assert (zero.qty, zero.reason) == (0, "qty_zero")


def test_the_deepest_discount_ranks_first() -> None:
    ranked = PROFILE.score([offer(price=21_000, sku="a"), offer(price=15_000, sku="b")], S, Context())
    assert [s.offer.sku for s in ranked] == ["b", "a"]


def test_revalidation_keeps_lowers_or_fails() -> None:
    original = Size(3, 63_000, "GEL")
    assert PROFILE.revalidate(original, offer(price=21_000), S, Context()).result is Revalidation.OK
    less = PROFILE.revalidate(original, offer(price=21_000, stock=2), S, Context())
    assert (less.result, less.size) == (Revalidation.REDUCED, Size(2, 42_000, "GEL"))
    assert PROFILE.revalidate(original, offer(price=25_000), S, Context()).result is Revalidation.FAILED


@pytest.mark.parametrize(
    ("change", "error"),
    [
        ({"min_discount_pct": None}, "price_rule_missing"),
        ({"deep_discount_pct": "20"}, "deep_discount_below_min"),
        ({"default_qty": 7}, "default_qty_above_max_per_sku"),
        ({"max_qty_per_order": 5}, "qty_caps_below_max_per_sku"),
        ({"max_order_amount_minor": 600_000}, "order_amount_above_industry_limit"),
        ({"allowed_sizes": ["40", "M"]}, "mixed_size_systems"),
        ({"allowed_brands": []}, "at least 1"),
        ({"min_discount_pct": "95"}, "less than or equal to 90"),
    ],
)
def test_a_contradictory_config_is_refused(change: dict, error: str) -> None:
    with pytest.raises(ValidationError, match=error):
        Settings(**BASE | change)
