"""J2: every field's bounds come from the database rows (field_definitions + industry_fields)."""

from __future__ import annotations

from datetime import date
from typing import Any

import pytest

from control_plane.journal import data
from control_plane.journal.schema import FieldSpec, Schema, check, ean_ok, parse_size_run, validate

TODAY = date(2026, 12, 5)
SEED = data.load()
DEFS = {d["key"]: d for d in SEED["field_definitions"]}


def schema_for(profile: str) -> Schema:
    """The same schema load() builds, from the seed rows (no database)."""
    specs = []
    for u in SEED["industry_fields"][profile]:
        d = DEFS[u["field_key"]]
        specs.append(
            FieldSpec(
                "industry",
                d["key"],
                d["value_type"],
                u.get("scope", "request"),
                u.get("required", False),
                True,
                d["tri_mode"],
                d.get("dictionary_kind"),
                u.get("step"),
                u.get("min_value"),
                u.get("max_value"),
                u.get("max_length"),
                u.get("default_json"),
                {},
                {},
                {},
                d["import_aliases"],
                u["sort"],
            )
        )
    options = {k: [dict(r) for r in rows] for k, rows in SEED["dictionaries"].items()}
    return Schema(profile, specs, options)


AUTO = schema_for("AUTO_AUCTION_AI")
FIELD = {f.key: f for f in AUTO.fields}


def camry(**kw: Any) -> dict[str, Any]:
    return {
        "title": "Camry A-112",
        "make": "Toyota",
        "models": ["Camry"],
        "market": ["US_COPART"],
        "year": {"from": 2017, "to": 2020},
        "budget_basis": "BID",
        "budget": {"to": "12000"},
        "currency": "USD",
        "run_condition": {"RUN_AND_DRIVE": "must"},
        "quantity": 1,
        "watch_until": "2026-12-19",
        "purchase_mode": "SHOW_ME",
    } | kw


def test_a_complete_car_request_is_valid() -> None:
    assert validate(AUTO, "request", camry(), TODAY) == {}


@pytest.mark.parametrize(
    ("change", "field", "reason"),
    [
        ({"make": "Toyta"}, "make", "unknown_option"),
        ({"models": ["Civic"]}, "models", "unknown_option"),  # a Honda model under Toyota
        ({"year": {"from": 2021, "to": 2017}}, "year", "from_above_to"),
        ({"year": {"from": 1985, "to": 2017}}, "year", "too_small"),
        ({"year": {"from": 2020, "to": 2028}}, "year", "too_large"),  # current year + 1 at most
        ({"quantity": 21}, "quantity", "too_large"),
        ({"quantity": 0}, "quantity", "too_small"),
        ({"odometer_max_km": "abc"}, "odometer_max_km", "not_a_number"),
        ({"budget": {"from": "5000"}}, "budget", "max_required"),
        ({"run_condition": {"RUN_AND_DRIVE": "prefer"}}, "run_condition", "need_must_or_exclude"),
        ({"colors": {"WHITE": "maybe"}}, "colors", "bad_mode"),
        ({"watch_until": "2026-12-01"}, "watch_until", "in_the_past"),
        ({"watch_until": "2027-04-01"}, "watch_until", "too_far"),
        ({"client_ref": "x" * 41}, "client_ref", "too_long"),
        ({"title": ""}, "title", "required"),
        ({"surprise": 1}, "surprise", "unknown_field"),
    ],
)
def test_each_bound_is_checked_with_a_reason(change: dict, field: str, reason: str) -> None:
    assert validate(AUTO, "request", camry(**change), TODAY).get(field) == reason


def test_dressup_lines_and_size_runs() -> None:
    dress = schema_for("FASHION_DISCOUNT")
    line = {
        "name": "Nike Air Max 90",
        "category": "FOOTWEAR",
        "size_run": "40:3, 41:3",
        "condition": "NEW_ORIGINAL",
        "max_unit_price": "250",
    }
    assert validate(dress, "line", line, TODAY) == {}
    assert (
        validate(dress, "line", line | {"size_run": "40:3, M:2"}, TODAY)["size_run"] == "mixed_size_systems"
    )
    assert validate(dress, "line", line | {"size_run": "40-3"}, TODAY)["size_run"] == "bad_size_run"
    assert parse_size_run("40:3, 41:3") == {"40": 3, "41": 3}


def test_extra_barcodes_and_regions() -> None:
    extra = schema_for("IMPORT_LANDED_COST")
    assert ean_ok("4006381333931")
    assert not ean_ok("4006381333932")
    line = {
        "name": "Coca-Cola 2L",
        "quantity": 10,
        "unit": "BOX",
        "pack_size": 6,
        "quality_grade": {"NEW": "must"},
        "max_unit_price": "4.20",
        "currency": "GEL",
    }
    assert validate(extra, "line", line, TODAY) == {}
    assert validate(extra, "line", line | {"sku": "123"}, TODAY)["sku"] == "bad_barcode"
    all_out = {"EU": "exclude", "US": "exclude", "CN": "exclude"}
    assert validate(extra, "line", line | {"regions": all_out}, TODAY)["regions"] == "all_excluded"


def test_an_unknown_value_type_is_never_accepted() -> None:
    odd = FieldSpec(
        "industry",
        "x",
        "mystery",
        "request",
        False,
        True,
        False,
        None,
        None,
        None,
        None,
        None,
        None,
        {},
        {},
        {},
        [],
        1,
    )
    assert check(odd, "anything", AUTO, {}, TODAY) == "unknown_type"


def test_every_field_use_points_at_a_definition_and_every_dictionary_exists() -> None:
    kinds = set(SEED["dictionaries"]) | {"brand", "asset", "wallet"}  # company-owned dictionaries
    for profile, uses in SEED["industry_fields"].items():
        for u in uses:
            d = DEFS[u["field_key"]]
            assert d.get("dictionary_kind") in kinds | {None}, (profile, d["key"])
