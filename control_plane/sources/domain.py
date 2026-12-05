"""Source adapters' domain (ADR-0025): what the agent asks a source and what a source gives back. Pure."""

from __future__ import annotations

from dataclasses import dataclass, field
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from typing import Any


class SourceError(Exception):
    """A source could not answer. `code` is shown to people (locale `src.err.<code>`), never a stack trace."""

    CODES = frozenset(
        {
            "needs_credentials",
            "unauthorized",
            "rate_limited",
            "unavailable",
            "bad_response",
            "bad_request",
            "blocked_host",
            "invalid_settings",
        }
    )

    def __init__(self, code: str, detail: str = "") -> None:
        super().__init__(f"{code}: {detail}" if detail else code)
        self.code = code if code in self.CODES else "bad_response"


@dataclass(frozen=True)
class Query:
    """What to look for, built from a request (or one line of it) by `queries.py`."""

    profile_code: str
    text: str = ""
    brand: str | None = None
    make: str | None = None
    models: tuple[str, ...] = ()
    year_from: int | None = None
    year_to: int | None = None
    asset: str | None = None
    limit: int = 20


@dataclass(frozen=True)
class Offer:
    """One thing a source offers, already in the journal's field keys (`attrs`); money in minor units."""

    external_ref: str
    title: str
    price_minor: int
    currency: str
    attrs: dict[str, Any] = field(default_factory=dict)
    url: str | None = None


def decimal(value: Any) -> Decimal:
    """An outside number (string or Decimal from JSON parsed with parse_float=Decimal) → Decimal."""
    if isinstance(value, bool | float):
        raise SourceError("bad_response", "number is not a decimal")
    try:
        number = Decimal(str(value))
    except (InvalidOperation, ValueError) as exc:
        raise SourceError("bad_response", f"not a number: {value!r}") from exc
    if not number.is_finite():
        raise SourceError("bad_response", "number is not finite")
    return number


def to_minor(value: Any) -> int:
    """Major units → minor units, half-up to the cent (sources quote more decimals than money needs)."""
    return int((decimal(value) * 100).quantize(Decimal(1), rounding=ROUND_HALF_UP))


def currency(value: Any) -> str:
    code = str(value or "").strip().upper()
    if len(code) != 3 or not code.isalpha():
        raise SourceError("bad_response", f"bad currency {value!r}")
    return code
