"""Data and code agree: every catalog profile has a plugin, and its default settings pass that plugin's
validation (so the demo companies always start from a valid, signed-off configuration)."""

from __future__ import annotations

import pytest

from control_plane.industries import catalog, registry

PROFILES = catalog.load()["profiles"]


@pytest.mark.parametrize("row", PROFILES, ids=[p["code"] for p in PROFILES])
def test_each_profile_has_a_plugin_and_valid_defaults(row: dict) -> None:
    plugin = registry.profile(row["code"])
    assert plugin.lifecycle == row["lifecycle"]
    settings = plugin.settings_schema(**row["default_settings"])
    assert settings.industry_24h_limit_minor == row["template_json"]["limit_24h_minor"]


def test_an_unknown_industry_has_no_plugin() -> None:
    with pytest.raises(KeyError):
        registry.profile("UNKNOWN")


def test_every_demo_company_points_at_a_profile() -> None:
    codes = {p["code"] for p in PROFILES}
    assert {c["profile_code"] for c in catalog.load()["demo_companies"]} <= codes


@pytest.mark.parametrize("row", PROFILES, ids=[p["code"] for p in PROFILES])
def test_every_dictionary_parameter_points_into_the_settings(row: dict) -> None:
    from control_plane.industries import paths

    keys = [p["key"] for p in row["parameters"]]
    assert len(keys) == len(set(keys))  # one key per parameter in a type's dictionary
    for p in row["parameters"]:
        assert paths.read(row["default_settings"], p["path"]) is not None, p["key"]
        assert p["section"] in {"main", "more"}
