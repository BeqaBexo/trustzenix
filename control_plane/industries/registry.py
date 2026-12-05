"""Industry code → plugin (spec v2.1 §3.4). New industry = new package + one line here."""

from __future__ import annotations

from control_plane.industries import (
    auto_auction_ai,
    crypto_dip_reversal,
    fashion_discount,
    import_landed_cost,
)
from control_plane.industries.contract import IndustryProfile

PROFILES: dict[str, IndustryProfile] = {
    p.PROFILE.code: p.PROFILE
    for p in (fashion_discount, import_landed_cost, crypto_dip_reversal, auto_auction_ai)
}


def profile(code: str) -> IndustryProfile:
    """Unknown codes raise KeyError: an unknown industry never buys (fail closed)."""
    return PROFILES[code]
