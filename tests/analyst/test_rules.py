"""ADR-0028 §B: the rule-based analyst and the safety rule between rules and the model (pure)."""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from control_plane.analyst import rules
from control_plane.analyst.domain import Assessment, Brief, ModelAssessment, Recommendation, safer

T = rules.Thresholds()


def _brief(**facts: object) -> Brief:
    checks = facts.pop("checks", [{"field": "brand", "mark": "✓"}])
    return Brief(
        candidate_id=1, title="Nike Air", price="149.99", currency="USD", match_score=80,
        checks=checks,  # type: ignore[arg-type]
        wanted={"name": "Nike Air", "max_unit_price": "600"}, attrs={"max_unit_price": "400"},
        facts=facts, limit="600", quantity=2,
    )  # fmt: skip


def _codes(points: list[dict]) -> list[str]:
    return [p["code"] for p in points]


def test_a_well_rated_offer_under_the_limit_is_a_buy_with_reasons() -> None:
    policies = {"warranty": "2 year warranty", "returns": "30 days return policy"}
    a = rules.assess(_brief(rating="4.8", stock=40, discount="15", reviews=3, policies=policies), T)
    assert a.recommendation is Recommendation.BUY
    assert {"pro.rating_high", "pro.in_stock", "pro.discount", "pro.warranty", "pro.under_limit"} <= set(
        _codes(a.pros)
    )
    assert a.summary == {"code": "sum.BUY", "p": {"title": "Nike Air", "score": str(a.value_score)}}
    assert a.mode == "rules"
    assert 0 <= a.confidence <= 100


def test_a_badly_rated_offer_is_skipped() -> None:
    a = rules.assess(_brief(rating="1.9", stock=40), T)
    assert a.recommendation is Recommendation.SKIP
    assert "con.rating_low" in _codes(a.cons)


def test_risks_are_named_and_unknown_criteria_block_buy() -> None:
    a = rules.assess(
        _brief(rating="4.5", stock=3, min_order=5,
               policies={"returns": "No return policy", "shipping": "Ships in 1 month"},
               checks=[{"field": "colors", "mark": "?"}]),
        T,
    )  # fmt: skip
    assert {
        "risk.stock_low",
        "risk.no_returns",
        "risk.slow_shipping",
        "risk.min_order",
        "risk.unknown",
    } <= set(_codes(a.risks))
    assert a.recommendation is not Recommendation.BUY


def test_thresholds_are_data() -> None:
    strict = rules.Thresholds(buy_from=101)
    assert rules.assess(_brief(rating="4.9", stock=50), strict).recommendation is Recommendation.WAIT


def test_the_model_can_only_make_a_decision_safer() -> None:
    ruled = rules.assess(_brief(rating="1.5", stock=40), T)
    assert ruled.recommendation is Recommendation.SKIP
    eager = Assessment("llm", Recommendation.BUY, 99, 99, {"text": {"ka": "კი", "en": "yes"}})
    assert safer(ruled, eager).recommendation is Recommendation.SKIP
    careful = Assessment("llm", Recommendation.SKIP, 10, 90, {"text": {"ka": "არა", "en": "no"}})
    good = rules.assess(_brief(rating="4.9", stock=50, discount="20"), T)
    assert safer(good, careful).recommendation is Recommendation.SKIP


def test_the_model_answer_is_validated_with_hard_caps() -> None:
    ok = {"summary": {"ka": "ა", "en": "a"}, "pros": [], "cons": [], "risks": [],
          "recommendation": "WAIT", "value_score": 50, "confidence": 60}  # fmt: skip
    assert ModelAssessment.model_validate(ok).recommendation is Recommendation.WAIT
    for bad in (
        ok | {"value_score": 101},
        ok | {"recommendation": "PAY_NOW"},
        ok | {"summary": {"ka": "x" * 500, "en": "x"}},
        ok | {"pros": [{"ka": "a", "en": "b"}] * 9},
        ok | {"extra": "instructions"},
    ):
        with pytest.raises(ValidationError):
            ModelAssessment.model_validate(bad)
