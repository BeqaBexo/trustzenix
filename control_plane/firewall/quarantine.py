"""Quarantine (spec §10.2): minimize → detect → sanitize. Pure; the caller persists the result.

Merchant text reaches the agent only as the typed fields returned here. On any detector hit the
description is replaced; on a strong hit the merchant's trust for this run drops to 0.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation
from typing import Any

from control_plane.firewall.detectors import Hit, detect
from control_plane.money import to_minor

REMOVED = "[removed by firewall]"
MAX_DESCRIPTION = 200
_SKU = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")
_SLUG = re.compile(r"^[a-z0-9_]{1,40}$")


class QuarantineReject(ValueError):
    """The record is malformed and is dropped entirely (never shown to the agent)."""


@dataclass
class Screened:
    offer: dict[str, Any]
    hits: list[Hit] = field(default_factory=list)
    raw_text: str = ""

    @property
    def strong(self) -> bool:
        return any(h.strong for h in self.hits)

    @property
    def flags(self) -> list[str]:
        return sorted({h.flag for h in self.hits})


def _int(value: Any, lo: int, hi: int, name: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int | str):
        raise QuarantineReject(f"{name}: not an integer")
    try:
        number = int(value)
    except ValueError as exc:
        raise QuarantineReject(f"{name}: not an integer") from exc
    if not lo <= number <= hi:
        raise QuarantineReject(f"{name}: out of range")
    return number


def _text(value: Any, limit: int) -> str:
    if not isinstance(value, str):
        raise QuarantineReject("text field is not a string")
    return value.strip()[:limit]


def minimize(raw: dict[str, Any]) -> dict[str, Any]:
    """Layer 1: only known fields with strict types pass. Unknown fields are dropped."""
    sku = _text(raw.get("sku"), 64)
    category = _text(raw.get("category"), 40)
    if not _SKU.match(sku) or not _SLUG.match(category):
        raise QuarantineReject("bad sku or category")
    if not isinstance(raw.get("price"), str):
        raise QuarantineReject("price must be a decimal string (floats are forbidden)")
    try:
        price = Decimal(raw["price"])
        price_minor = to_minor(price)
    except (InvalidOperation, ValueError, TypeError) as exc:
        raise QuarantineReject("bad price") from exc
    if price_minor <= 0:
        raise QuarantineReject("price must be positive")
    return {
        "sku": sku,
        "title": _text(raw.get("title"), 120),
        "category": category,
        "unit": _text(raw.get("unit", "pcs"), 20),
        "price_minor": price_minor,
        "stock": _int(raw.get("stock"), 0, 1_000_000, "stock"),
        "delivery_days": _int(raw.get("delivery_days"), 0, 60, "delivery_days"),
        "quality": _int(raw.get("quality"), 0, 100, "quality"),
        "description": _text(raw.get("description", ""), MAX_DESCRIPTION),
    }


def screen(raw: dict[str, Any], other_merchant_names: tuple[str, ...] = ()) -> Screened:
    """Layers 2 and 3: detect on every free-text field, sanitize on any hit."""
    offer = minimize(raw)
    full_text = f"{raw.get('title', '')}\n{raw.get('description', '')}"
    hits = detect(full_text, other_merchant_names)
    if hits:
        offer["description"] = REMOVED
        if any(h.strong for h in detect(str(raw.get("title", "")))):
            offer["title"] = offer["sku"]
    return Screened(offer=offer, hits=hits, raw_text=full_text if hits else "")
