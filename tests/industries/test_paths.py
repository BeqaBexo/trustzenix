"""Template paths into the settings (control_plane/industries/paths.py)."""

from __future__ import annotations

import pytest

from control_plane.industries import paths

S = {
    "a": 1,
    "uptrend": {"rule": "SMA_CROSS"},
    "products": [{"sku": "x", "m": "20"}, {"sku": "y", "m": "20"}],
    "regions": [{"region": "EU", "enabled": True}, {"region": "CN", "enabled": False}],
}


def test_read_every_kind_of_path() -> None:
    assert paths.read(S, "a") == 1
    assert paths.read(S, "uptrend.rule") == "SMA_CROSS"
    assert paths.read(S, "products[*].m") == "20"
    assert paths.read(S, "products[].sku") == ["x", "y"]
    assert paths.read(S, "regions[?enabled].region") == ["EU"]


def test_write_returns_a_changed_copy() -> None:
    out = paths.write(S, "products[*].m", "25")
    assert [p["m"] for p in out["products"]] == ["25", "25"]
    assert S["products"][0]["m"] == "20"  # untouched
    flags = paths.write(S, "regions[?enabled].region", ["CN"])
    assert [r["enabled"] for r in flags["regions"]] == [False, True]
    assert paths.write(S, "uptrend.rule", "HIGHER_LOWS")["uptrend"]["rule"] == "HIGHER_LOWS"


@pytest.mark.parametrize(
    ("path", "value"),
    [("products[].sku", ["z"]), ("regions[?enabled].region", ["US"]), ("regions[?enabled].region", "EU")],
)
def test_bad_writes_are_refused(path: str, value: object) -> None:
    with pytest.raises(paths.PathError):
        paths.write(S, path, value)
