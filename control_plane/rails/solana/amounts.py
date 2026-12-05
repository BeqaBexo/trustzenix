"""USDC amounts (spec-solana §4.3): Decimal ↔ integer base units, 6 decimals, never a float."""

from __future__ import annotations

from decimal import Decimal, InvalidOperation

DECIMALS = 6
_SCALE = Decimal(10) ** DECIMALS


class AmountError(ValueError):
    """More than 6 decimals, negative, not finite or not a number."""


def to_base_units(amount: Decimal | str) -> int:
    try:
        value = Decimal(amount)
    except (InvalidOperation, TypeError) as exc:
        raise AmountError(f"not a decimal amount: {amount!r}") from exc
    if not value.is_finite() or value < 0:
        raise AmountError(f"amount must be finite and ≥ 0: {amount!r}")
    scaled = value.scaleb(DECIMALS)
    if scaled != scaled.to_integral_value():
        raise AmountError(f"USDC has {DECIMALS} decimals: {amount!r}")
    return int(scaled.to_integral_exact())


def from_base_units(base: int) -> Decimal:
    return (Decimal(base) / _SCALE).quantize(Decimal(1).scaleb(-DECIMALS))


def fmt_usdc(base: int) -> str:
    """Human text with two to six decimals: 0.85, 12.50, 0.000001."""
    text = f"{from_base_units(base):f}".rstrip("0")
    whole, _, frac = text.partition(".")
    return f"{whole}.{frac.ljust(2, '0')}"
