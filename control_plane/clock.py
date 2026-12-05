"""Single source of time so tests can freeze it. Always timezone-aware (Asia/Tbilisi for display)."""

from __future__ import annotations

from datetime import UTC, datetime
from zoneinfo import ZoneInfo

TBILISI = ZoneInfo("Asia/Tbilisi")

_frozen: datetime | None = None


def now() -> datetime:
    return _frozen if _frozen is not None else datetime.now(UTC)


def freeze(at: datetime | None) -> None:
    """Test helper: freeze (or unfreeze with None) the clock."""
    global _frozen
    _frozen = at


def local(dt: datetime) -> datetime:
    return dt.astimezone(TBILISI)
