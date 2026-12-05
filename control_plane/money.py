"""Money is integer tetri internally (340.00 GEL = 34000). float is forbidden (CLAUDE.md)."""

from __future__ import annotations

from decimal import ROUND_HALF_UP, Decimal, InvalidOperation

TETRI_PER_GEL = 100


def to_minor(amount: Decimal | int | str) -> int:
    """GEL amount → tetri. Rejects floats and sub-tetri precision instead of rounding silently."""
    if isinstance(amount, float):
        raise TypeError("float amounts are forbidden; use Decimal or str")
    try:
        value = Decimal(str(amount))
    except InvalidOperation as exc:
        raise ValueError(f"not a money amount: {amount!r}") from exc
    if not value.is_finite():
        raise ValueError("amount must be finite")
    minor = value * TETRI_PER_GEL
    if minor != minor.to_integral_value():
        raise ValueError(f"more than 2 decimal places: {amount!r}")
    return int(minor)


def to_major(minor: int) -> Decimal:
    """tetri → GEL Decimal with exactly 2 places."""
    return (Decimal(minor) / TETRI_PER_GEL).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


def fmt_gel(minor: int) -> str:
    """'340.00 ₾' — same format in both languages (§13)."""
    return f"{to_major(minor)} ₾"
