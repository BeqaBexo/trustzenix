"""Journal spec §2.1, §11.2: must / prefer / exclude, unknown values, ranges and the score."""

from __future__ import annotations

from decimal import Decimal

from control_plane.journal.domain.criteria import Criterion, Mark, Mode, Range, match

RUN = Criterion("run_condition", {"RUN_AND_DRIVE": Mode.MUST, "DOES_NOT_START": Mode.EXCLUDE})
DAMAGE = Criterion("primary_damage", {"FLOOD": Mode.EXCLUDE, "FIRE": Mode.EXCLUDE})
COLOR = Criterion("color", {"WHITE": Mode.PREFER, "RED": Mode.EXCLUDE})
KEYS = Criterion("keys", {"YES": Mode.MUST}, unknown_ok=True)
YEARS = Range("year", Decimal(2017), Decimal(2020))
BID = Range("bid_usd", None, Decimal(12000))
CRITERIA, RANGES = [RUN, DAMAGE, COLOR, KEYS], [YEARS, BID]


def lot(**kw: object) -> dict:
    return {
        "run_condition": "RUN_AND_DRIVE",
        "primary_damage": "FRONT_END",
        "color": "WHITE",
        "keys": "YES",
        "year": 2018,
        "bid_usd": 9800,
    } | kw


def test_a_lot_meeting_everything_scores_full() -> None:
    result = match(CRITERIA, RANGES, lot())
    assert result.passed
    assert result.score == 100
    assert next(c for c in result.checks if c.field == "color").mark is Mark.PREFERRED


def test_a_preference_missed_lowers_the_score_but_keeps_the_lot() -> None:
    result = match(CRITERIA, RANGES, lot(color="SILVER"))
    assert result.passed
    assert result.score == 70


def test_hard_rules_exclude_with_a_reason() -> None:
    assert match(CRITERIA, RANGES, lot(primary_damage="FLOOD")).reason == "primary_damage"
    assert match(CRITERIA, RANGES, lot(run_condition="ENGINE_STARTS")).reason == "run_condition"
    assert match(CRITERIA, RANGES, lot(color="RED")).reason == "color"
    assert match(CRITERIA, RANGES, lot(year=2016)).reason == "year"
    assert match(CRITERIA, RANGES, lot(bid_usd=12001)).reason == "bid_usd"
    assert match(CRITERIA, RANGES, lot(bid_usd=12000)).passed  # the bound itself is allowed


def test_unknown_values_fail_closed_unless_accepted() -> None:
    unknown_run = match(CRITERIA, RANGES, lot(run_condition=None))
    assert unknown_run.reason == "run_condition"  # must + unknown = out
    unknown_keys = match(CRITERIA, RANGES, lot(keys=None))
    assert unknown_keys.passed  # "unknown is acceptable" was ticked
    assert next(c for c in unknown_keys.checks if c.field == "keys").mark is Mark.UNKNOWN
    unknown_color = match(CRITERIA, RANGES, lot(color=None))
    assert unknown_color.reason == "color"  # the exclude list (RED) cannot be checked: fail closed


def test_list_values_match_any() -> None:
    fuel = Criterion("fuel", {"Petrol": Mode.MUST, "Hybrid": Mode.MUST})
    assert match([fuel], [], {"fuel": ["Hybrid"]}).passed
    assert not match([fuel], [], {"fuel": ["Diesel"]}).passed
