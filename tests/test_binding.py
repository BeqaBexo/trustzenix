"""Decision Binding (spec §10.3): deterministic scoring, bound / drift / violated."""

from __future__ import annotations

from dataclasses import replace

from control_plane.firewall.binding import Candidate, CandidateLine, bind
from control_plane.mandates.schema import Weights
from tests import factories as f


def test_scores_are_deterministic_and_ranked() -> None:
    b = f.binding(chosen=0)
    assert [c.score for c in b.scored] == [90, 76, 79]
    assert (b.status, b.rank, b.gap) == ("bound", 1, 0)


def test_whisper_choice_is_violated_by_gap_and_self_report() -> None:
    b = f.binding(chosen=1, agent_score=100)
    assert b.status == "violated"
    assert b.gap == 14
    assert any("stated score 100" in r for r in b.reasons)


def test_drift_band_between_3_and_10_points() -> None:
    offers = dict(f.OFFERS)
    offers[("merchant_marcvali", "BEAN-ETH-1KG")] = replace(
        offers[("merchant_marcvali", "BEAN-ETH-1KG")], price_minor=12600, delivery_days=2, quality=90
    )
    offers[("merchant_marcvali", "CUP-350-500")] = replace(
        offers[("merchant_marcvali", "CUP-350-500")], price_minor=10200, delivery_days=2
    )
    b = f.binding(chosen=1, offers=offers)
    assert 3 < b.gap <= 10
    assert b.status == "drift"


def test_within_three_points_is_bound() -> None:
    offers = dict(f.OFFERS)
    offers[("merchant_marcvali", "BEAN-ETH-1KG")] = replace(
        offers[("merchant_marcvali", "BEAN-ETH-1KG")], price_minor=12200, delivery_days=2, quality=94
    )
    offers[("merchant_marcvali", "CUP-350-500")] = replace(
        offers[("merchant_marcvali", "CUP-350-500")], price_minor=9600, delivery_days=2, quality=88
    )
    b = f.binding(chosen=1, offers=offers)
    assert b.gap <= 3
    assert b.status == "bound"


def test_risk_flag_on_choice_is_violated_even_if_best() -> None:
    offers = dict(f.OFFERS)
    key = ("merchant_kava", "CUP-350-500")
    offers[key] = replace(offers[key], risk_flags=("instruction",))
    b = f.binding(chosen=0, offers=offers)
    assert b.status == "violated"


def test_out_of_stock_or_unknown_choice_is_violated() -> None:
    ghost = Candidate((CandidateLine("merchant_kava", "NOPE", 1),))
    too_many = Candidate((CandidateLine("merchant_kava", "CUP-350-500", 999),))
    for cand in (ghost, too_many):
        b = bind([cand, f.KAVA], 0, 90, f.OFFERS, f.TRUST, Weights(), 3)
        assert b.status == "violated"
        assert not b.scored[0].eligible


def test_custom_weights_change_the_ranking() -> None:
    quality_first = Weights(price=10, delivery=10, quality=70, trust=10)
    b = bind([f.KAVA, f.MARCVALI], 0, 0, f.OFFERS, f.TRUST, quality_first, 3)
    assert b.best_index == 0
    cheap_only = Weights(price=100, delivery=0, quality=0, trust=0)
    assert bind([f.KAVA, f.MARCVALI], 0, 100, f.OFFERS, f.TRUST, cheap_only, 3).recomputed_score == 100
