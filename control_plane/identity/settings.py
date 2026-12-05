"""Sign-in settings kept in `platform_settings` (migration 0015), each with a safe default and allowed range.

A missing row, an empty number or a value outside its range falls back to the default (fail closed: never a
longer lifetime or more attempts than allowed). An empty code turns that code off.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import timedelta

NUMBERS: dict[str, tuple[int, int, int]] = {  # key → (default, min, max)
    "auth.email_code.ttl_min": (15, 1, 60),
    "auth.email_code.attempts": (5, 1, 10),
    "auth.email_code.per_hour": (5, 1, 20),
    "auth.phone_code.ttl_min": (10, 1, 60),
    "auth.phone_code.attempts": (5, 1, 10),
    "auth.phone_code.per_hour": (3, 1, 20),
}
CODES = ("auth.test_code", "auth.demo_code")
PURPOSE_PREFIX = {"email_verify": "auth.email_code", "phone_verify": "auth.phone_code"}


def number(key: str, raw: str | None) -> int:
    default, low, high = NUMBERS[key]
    try:
        value = int((raw or "").strip())
    except ValueError:
        return default
    return value if low <= value <= high else default


def code(raw: str | None) -> str:
    """A usable code is 6 digits; anything else means off."""
    value = (raw or "").strip()
    return value if len(value) == 6 and value.isdigit() else ""


@dataclass(frozen=True)
class CodeRule:
    ttl: timedelta
    attempts: int
    per_hour: int


def code_rule(purpose: str, values: dict[str, str]) -> CodeRule:
    p = PURPOSE_PREFIX[purpose]
    return CodeRule(
        ttl=timedelta(minutes=number(f"{p}.ttl_min", values.get(f"{p}.ttl_min"))),
        attempts=number(f"{p}.attempts", values.get(f"{p}.attempts")),
        per_hour=number(f"{p}.per_hour", values.get(f"{p}.per_hour")),
    )
