"""Re-validation of the offer behind a purchase (user spec §5.1): the lot must still be live and its
price must not have moved past the tolerance. A retry (110 → confirm, 120 → room) never pays more than
first agreed."""

from __future__ import annotations

from dataclasses import dataclass
from decimal import ROUND_HALF_UP, Decimal

from sqlmodel import select
from sqlmodel.ext.asyncio.session import AsyncSession

from control_plane.guard.domain.status import Event, Revalidation, revalidated_amount
from control_plane.journal.models import SourceOffer
from control_plane.sources import service as sources


@dataclass(frozen=True)
class Fresh:
    event: Event | None  # None: still valid
    offer_total_minor: int = 0  # in the offer's currency


async def live_offer(s: AsyncSession, source: str, external_ref: str) -> SourceOffer | None:
    query = select(SourceOffer).where(SourceOffer.source == source, SourceOffer.external_ref == external_ref)
    offer = (await s.exec(query)).first()  # row-level security: shared demo rows or this company's own
    if offer is None or not offer.active or not await sources.fresh_enough(s, offer):
        return None  # gone, or a live offer nobody re-checked recently: never paid on stale data
    return offer


def first_check(offer: SourceOffer | None, seen_unit_minor: int, qty: int, drift_pct: Decimal) -> Fresh:
    """At the start: the price the person saw may have moved, but by no more than the tolerance."""
    if offer is None:
        return Fresh(Event.LOT_CLOSED)
    ceiling = Decimal(seen_unit_minor) * (1 + drift_pct / 100)
    if offer.price_minor <= 0 or Decimal(offer.price_minor) > ceiling:
        return Fresh(Event.REVALIDATION_FAILED)
    return Fresh(None, offer.price_minor * qty)


def retry_check(offer: SourceOffer | None, agreed_total_minor: int, qty: int) -> Fresh:
    """Before a delayed payment: the same or a lower price only (spec v2.1 §7.3)."""
    if offer is None:
        return Fresh(Event.LOT_CLOSED)
    result, total = revalidated_amount(agreed_total_minor, offer.price_minor * qty)
    if result is Revalidation.FAILED:
        return Fresh(Event.REVALIDATION_FAILED)
    return Fresh(None, total)


def to_base(offer_minor: int, rate: Decimal) -> int:
    """Offer currency → the company's base currency; `rate` = base units per one offer unit (half-up)."""
    return int((Decimal(offer_minor) * rate).quantize(Decimal(1), rounding=ROUND_HALF_UP))
