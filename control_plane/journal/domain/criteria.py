"""Criteria with three modes (Journal spec §2.1) and matching (§4.1, §11): pure functions, no LLM.

must    — the offer's value must be one of these, or the offer is out
prefer  — not required; raises the score and the order
exclude — if the offer's value is one of these, the offer is out

An unknown value (the source did not say) fails `must` and `exclude` unless the criterion accepts unknowns
(fail closed); on `prefer` it simply earns nothing. The same rule for every industry.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from decimal import Decimal
from enum import StrEnum
from typing import Any


class Mode(StrEnum):
    MUST = "must"
    PREFER = "prefer"
    EXCLUDE = "exclude"


class Mark(StrEnum):
    OK = "✓"
    FAIL = "✗"
    UNKNOWN = "?"
    PREFERRED = "☆"


@dataclass(frozen=True)
class Criterion:
    field: str
    modes: dict[str, Mode]  # value code → mode
    unknown_ok: bool = False
    weight: int = 10  # score points a preferred match is worth (data: field_configs)

    def values(self, mode: Mode) -> set[str]:
        return {v for v, m in self.modes.items() if m is mode}


@dataclass(frozen=True)
class Range:
    """A numeric bound: offer value within [low, high]; None = open."""

    field: str
    low: Decimal | None = None
    high: Decimal | None = None
    unknown_ok: bool = False


@dataclass(frozen=True)
class Check:
    field: str
    mark: Mark
    value: str
    expected: str
    points: int = 0


@dataclass(frozen=True)
class MatchResult:
    passed: bool
    score: int  # 0–100
    checks: list[Check] = field(default_factory=list)

    @property
    def reason(self) -> str | None:
        """The first hard failure, for the 'excluded' list."""
        return next((c.field for c in self.checks if c.mark is Mark.FAIL), None)


def _as_set(value: Any) -> set[str] | None:
    if value is None or value == "" or value == []:
        return None
    if isinstance(value, (list, tuple, set)):
        return {str(v) for v in value}
    return {str(value)}


def check_criterion(c: Criterion, offer_value: Any) -> Check:
    got = _as_set(offer_value)
    must, exclude, prefer = c.values(Mode.MUST), c.values(Mode.EXCLUDE), c.values(Mode.PREFER)
    shown = ", ".join(sorted(got)) if got else "—"
    if got is None:
        hard = bool(must or exclude)
        return Check(c.field, Mark.FAIL if hard and not c.unknown_ok else Mark.UNKNOWN, shown, "")
    if must and not (got & must):
        return Check(c.field, Mark.FAIL, shown, " | ".join(sorted(must)))
    if exclude and (got & exclude):
        return Check(c.field, Mark.FAIL, shown, "≠ " + " | ".join(sorted(exclude)))
    if prefer:
        hit = bool(got & prefer)
        return Check(
            c.field,
            Mark.PREFERRED if hit else Mark.OK,
            shown,
            " | ".join(sorted(prefer)),
            c.weight if hit else 0,
        )
    return Check(c.field, Mark.OK, shown, "")


def check_range(r: Range, offer_value: Any) -> Check:
    if offer_value is None or offer_value == "":
        return Check(
            r.field, Mark.OK if r.unknown_ok else Mark.FAIL if (r.low or r.high) else Mark.UNKNOWN, "—", ""
        )
    v = Decimal(str(offer_value))
    ok = (r.low is None or v >= r.low) and (r.high is None or v <= r.high)
    expected = f"{r.low if r.low is not None else ''}–{r.high if r.high is not None else ''}"
    return Check(r.field, Mark.OK if ok else Mark.FAIL, str(v), expected)


def match(criteria: list[Criterion], ranges: list[Range], offer: dict[str, Any]) -> MatchResult:
    """Every criterion's mark and a 0–100 score: hard filters decide, preferences rank."""
    checks = [check_criterion(c, offer.get(c.field)) for c in criteria]
    checks += [check_range(r, offer.get(r.field)) for r in ranges]
    passed = all(c.mark is not Mark.FAIL for c in checks)
    possible = sum(c.weight for c in criteria if c.values(Mode.PREFER))
    earned = sum(c.points for c in checks)
    base = 70 if passed else 0  # every hard rule held
    score = base + (30 * earned // possible if possible and passed else (30 if passed else 0))
    return MatchResult(passed, min(score, 100), checks)
