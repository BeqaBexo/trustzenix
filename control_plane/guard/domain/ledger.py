"""The append-only money ledger (spec v2.1 §6.3): RESERVE, RELEASE, SETTLE, ADJUST. Used amounts are its sums,
so every figure on a limit can be traced to entries."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from enum import StrEnum


class Kind(StrEnum):
    RESERVE = "RESERVE"  # 110: held against the limits until approved or cancelled
    RELEASE = "RELEASE"  # 313: the reservation is let go
    SETTLE = "SETTLE"  # 0: paid
    ADJUST = "ADJUST"  # partial capture (negative) after settlement


@dataclass(frozen=True)
class Entry:
    transaction_id: str
    kind: Kind
    amount_minor: int  # tetri; ADJUST may be negative
    qty: int
    at: datetime  # UTC
    tags: dict[str, str] = field(default_factory=dict)  # industry, category, source, sku (on RESERVE)


@dataclass(frozen=True)
class Position:
    """One transaction as the limits see it."""

    tags: dict[str, str]
    amount_minor: int
    qty: int
    settled_at: datetime | None  # None: an open reservation


def positions(entries: list[Entry]) -> list[Position]:
    """Settled transactions (with their adjustments) and open reservations; released ones are gone."""
    by_tx: dict[str, list[Entry]] = {}
    for e in entries:
        by_tx.setdefault(e.transaction_id, []).append(e)
    out = []
    for group in by_tx.values():
        kinds = {e.kind for e in group}
        tags = next((e.tags for e in group if e.kind is Kind.RESERVE and e.tags), None)
        tags = tags or next((e.tags for e in group if e.tags), {})
        settle = next((e for e in group if e.kind is Kind.SETTLE), None)
        if settle is not None:
            adjust = sum(e.amount_minor for e in group if e.kind is Kind.ADJUST)
            out.append(Position(tags, settle.amount_minor + adjust, settle.qty, settle.at))
        elif Kind.RESERVE in kinds and Kind.RELEASE not in kinds:
            reserve = next(e for e in group if e.kind is Kind.RESERVE)
            out.append(Position(tags, reserve.amount_minor, reserve.qty, None))
    return out
