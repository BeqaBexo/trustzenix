"""The industry plugin contract (spec v2.1 §3.4, §4.2).

Every method is a pure function: no LLM, no network, no clock. Prices, rates and valuations come in as
arguments. A Decision lists every condition with its value and threshold, so the Audit Log and the admin
table can say why the agent bought or did not (reason codes, §4.2).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from decimal import ROUND_FLOOR, ROUND_HALF_UP, Decimal
from enum import StrEnum
from typing import Any, Protocol

from pydantic import BaseModel, ConfigDict

from control_plane.guard.domain.status import Revalidation


class Lifecycle(StrEnum):
    """How money moves once the limits allow it (user spec, 2026-12-05): the payment runs at once; nothing is
    held on the card. Crypto adds a separate wallet transfer (§4.6)."""

    INSTANT_PAY = "INSTANT_PAY"
    INSTANT_WALLET_TRANSFER = "INSTANT_WALLET_TRANSFER"


class Strict(BaseModel):
    """Settings and offers: unknown fields are refused, values are checked on the way in (§4.8)."""

    model_config = ConfigDict(extra="forbid", frozen=True)


@dataclass(frozen=True)
class Condition:
    code: str  # reason code, e.g. "discount", "brand", "margin"
    ok: bool
    value: str = ""
    threshold: str = ""


@dataclass(frozen=True)
class Decision:
    buy: bool
    conditions: list[Condition]
    needs_human: bool = False  # e.g. a low-confidence AI valuation: same flow as 110 (§4.7)

    @property
    def reason(self) -> str | None:
        """The first failing condition's code, or None when every condition holds."""
        return next((c.code for c in self.conditions if not c.ok), None)


def decide(conditions: list[Condition], needs_human: bool = False) -> Decision:
    return Decision(all(c.ok for c in conditions), conditions, needs_human)


@dataclass(frozen=True)
class Size:
    """How much to buy: pieces and the amount in minor units of `currency`."""

    qty: int
    amount_minor: int
    currency: str
    reason: str | None = None  # why nothing is bought (qty_zero, below_moq…)


@dataclass(frozen=True)
class Scored:
    offer: Any
    score: Decimal


@dataclass(frozen=True)
class Recheck:
    result: Revalidation
    size: Size | None
    decision: Decision


@dataclass
class Context:
    """What the plugins may know besides the offer; filled by the application layer, never by the agent."""

    now: Any = None  # aware datetime (UTC)
    fx_to_gel: dict[str, Decimal] = field(default_factory=dict)  # currency → GEL per unit
    bought_sku_24h: int = 0  # pieces of this SKU in the last 24 h (Limit Engine, metric=QUANTITY)
    reorder_need: int | None = None  # EXTRA_GE: how many the shop still needs
    free_limit_minor: int | None = None  # CRYPTO: the free 24 h limit, under the lock
    valuation: Any = None  # AUTO_IMPORT: the ValuationPort's data


class IndustryProfile(Protocol):
    code: str
    lifecycle: Lifecycle
    settings_schema: type[BaseModel]
    offer_schema: type[BaseModel]

    def evaluate(self, offer: Any, settings: Any, ctx: Context) -> Decision: ...
    def size(self, offer: Any, settings: Any, ctx: Context) -> Size: ...
    def score(self, offers: list[Any], settings: Any, ctx: Context) -> list[Scored]: ...
    def revalidate(self, original: Size, fresh: Any, settings: Any, ctx: Context) -> Recheck: ...


# ── shared arithmetic (Decimal only; amounts stay integers) ───────────────────────────────────────────
HUNDRED = Decimal(100)


def pct(part: Decimal | int, whole: Decimal | int) -> Decimal:
    """part / whole in percent, 2 places; whole must be positive."""
    if Decimal(whole) <= 0:
        raise ValueError("a percentage needs a positive base")
    return (Decimal(part) * HUNDRED / Decimal(whole)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


def to_int(value: Decimal) -> int:
    """Round a computed money amount to whole minor units (half up)."""
    return int(value.quantize(Decimal(1), rounding=ROUND_HALF_UP))


def floor_div(a: int, b: int) -> int:
    if b <= 0:
        raise ValueError("division by a non-positive amount")
    return int((Decimal(a) / Decimal(b)).to_integral_value(rounding=ROUND_FLOOR))


def recheck(profile: IndustryProfile, original: Size, fresh: Any, settings: Any, ctx: Context) -> Recheck:
    """Re-validation (§7.3): the conditions again on fresh data; the same or a smaller size, never larger."""
    decision = profile.evaluate(fresh, settings, ctx)
    if not decision.buy:
        return Recheck(Revalidation.FAILED, None, decision)
    size = profile.size(fresh, settings, ctx)
    if size.qty <= 0 or size.currency != original.currency:
        return Recheck(Revalidation.FAILED, None, decision)
    qty = min(size.qty, original.qty)
    amount = size.amount_minor * qty // size.qty if size.qty else 0
    if amount <= 0 or amount > original.amount_minor:
        return Recheck(Revalidation.FAILED, None, decision)
    result = (
        Revalidation.OK if (qty, amount) == (original.qty, original.amount_minor) else Revalidation.REDUCED
    )
    return Recheck(result, Size(qty, amount, size.currency), decision)
