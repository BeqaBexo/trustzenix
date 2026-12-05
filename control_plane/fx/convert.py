"""Pure GEL conversion (ADR-0014). Used to build a cart and, independently, by the policy to verify it.

Integers in minor units and Decimal rates only. NBG quotes GEL per `quantity` units of the currency.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from decimal import ROUND_HALF_UP, Decimal
from typing import Any

from control_plane.money import to_minor


@dataclass(frozen=True)
class Snapshot:
    currency: str
    rate: Decimal
    quantity: int
    rate_date: date
    source: str = "NBG"


def to_gel_minor(orig_minor: int, rate: Decimal, quantity: int) -> int:
    """Foreign minor units (cents) → tetri, half-up."""
    return int((Decimal(orig_minor) * rate / quantity).quantize(Decimal("1"), rounding=ROUND_HALF_UP))


def quote_in_gel(quote: dict[str, Any], rate: Decimal, quantity: int) -> tuple[dict[str, int], int]:
    """(unit price per SKU in tetri, total in tetri) for a signed foreign-currency quote.

    Unit prices convert one by one, so a clean quote equals the converted search prices exactly; any part of
    the total that is not explained by its lines (a fee, a swap) converts on its own and stays visible.
    """
    units = {
        str(ln["sku"]): to_gel_minor(to_minor(ln["unit_price"]), rate, quantity) for ln in quote["lines"]
    }
    lines_orig = sum(to_minor(ln["unit_price"]) * int(ln["qty"]) for ln in quote["lines"])
    lines_gel = sum(units[str(ln["sku"])] * int(ln["qty"]) for ln in quote["lines"])
    rest = to_minor(quote["total"]) - lines_orig
    return units, lines_gel + (to_gel_minor(rest, rate, quantity) if rest else 0)
