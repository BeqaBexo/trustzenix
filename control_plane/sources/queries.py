"""A journal request (or one of its lines) → what to ask a source (ADR-0025). Pure."""

from __future__ import annotations

from typing import Any

from control_plane.sources.domain import Query


def _first(value: Any) -> str | None:
    """The first wanted code of a set criterion: a list, a single value or a tri-mode dict {code: mode}."""
    if isinstance(value, dict):
        value = [k for k, m in value.items() if m in ("must", "prefer")]
    if isinstance(value, list):
        return str(value[0]) if value else None
    return str(value) if value not in (None, "") else None


def _codes(value: Any) -> tuple[str, ...]:
    if isinstance(value, dict):
        return tuple(str(k) for k, m in value.items() if m in ("must", "prefer"))
    if isinstance(value, list):
        return tuple(str(v) for v in value)
    return (str(value),) if value not in (None, "") else ()


def _year(value: Any, end: str) -> int | None:
    raw = value.get(end) if isinstance(value, dict) else None
    try:
        return int(str(raw)) if raw not in (None, "") else None
    except ValueError:
        return None


def build(profile_code: str, criteria: dict[str, Any], limit: int = 20) -> list[Query]:
    """One query per line (list industries) or one for the whole request."""
    lines = criteria.get("lines") or []
    targets = lines if lines else [criteria.get("request") or {}]
    return [q for q in (_one(profile_code, v, limit) for v in targets) if q is not None]


def _one(profile_code: str, v: dict[str, Any], limit: int) -> Query | None:
    if profile_code == "CRYPTO_DIP_REVERSAL":
        asset = _first(v.get("asset"))
        return Query(profile_code, asset=asset, limit=1) if asset else None
    if profile_code == "AUTO_AUCTION_AI":
        make = _first(v.get("make"))
        if not make:
            return None
        year = v.get("year")
        return Query(
            profile_code,
            make=make,
            models=_codes(v.get("models")),
            year_from=_year(year, "from"),
            year_to=_year(year, "to"),
            limit=limit,
        )
    text = str(v.get("name") or v.get("sku") or "").strip()[:100]
    brand = _first(v.get("brand"))
    return Query(profile_code, text=text, brand=brand, limit=limit) if text or brand else None
