"""AUTO_AUCTION_AI (spec v2.1 §4.7): bid on auction cars when a deterministic rule says so. The AI value is
data (ValuationPort), never the decision; a low confidence sends the bid to a human, it does not refuse it.

total_cost = bid + repair + shipping_and_customs × (1 + import_cost_buffer)
"""

from __future__ import annotations

from datetime import datetime, timedelta
from decimal import Decimal
from typing import Annotated, Literal

from pydantic import AwareDatetime, Field, model_validator

from control_plane.industries.contract import (
    HUNDRED,
    Condition,
    Context,
    Decision,
    Lifecycle,
    Recheck,
    Scored,
    Size,
    Strict,
    decide,
    recheck,
    to_int,
)

Market = Literal["CHINA_MARKET", "US_COPART"]
Damage = Literal["NONE", "FRONT", "REAR", "SIDE", "MECHANICAL", "HAIL", "FLOOD", "FRAME_CRITICAL", "FIRE"]
Title = Literal["CLEAN", "SALVAGE", "REBUILT", "PARTS_ONLY"]
APPROVAL_WINDOW = timedelta(minutes=10)


class Settings(Strict):
    industry_24h_limit_minor: int = Field(gt=0)
    enabled_markets: list[Market] = Field(min_length=1)
    allowed_makes: list[str] = Field(min_length=1)
    min_year: int = Field(ge=1980, le=2100)
    blocked_damage_types: list[Damage] = Field(default_factory=lambda: ["FLOOD", "FRAME_CRITICAL", "FIRE"])
    allowed_title_types: list[Title] = Field(default_factory=lambda: ["CLEAN", "SALVAGE"], min_length=1)
    min_discount_vs_market_pct: Annotated[Decimal, Field(gt=0, lt=100)] | None = None
    min_expected_profit_usd_minor: int | None = Field(default=None, gt=0)
    max_ai_risk_score: int = Field(default=40, ge=0, le=100)
    min_ai_confidence: Annotated[Decimal, Field(ge=0, le=1)] = Decimal("0.7")
    valuation_ttl_minutes: int = Field(default=30, ge=1, le=1440)
    max_bid_per_vehicle_usd_minor: int = Field(gt=0)
    import_cost_buffer_pct: Annotated[Decimal, Field(ge=0, le=100)] = Decimal(10)
    recheck_lot_and_price_on_retry: Literal[True] = True  # always on and locked

    @model_validator(mode="after")
    def _consistent(self) -> Settings:
        if self.min_discount_vs_market_pct is None and self.min_expected_profit_usd_minor is None:
            raise ValueError("profit_rule_missing")
        return self


class Offer(Strict):
    lot_id: str
    market: Market
    make: str
    year: int
    primary_damage: Damage
    secondary_damage: Damage = "NONE"
    title: Title
    bid_price_usd_minor: int = Field(gt=0)
    auction_ends_at: AwareDatetime
    sold: bool = False


class Valuation(Strict):
    ai_estimated_market_value_minor: int = Field(gt=0)
    ai_estimated_repair_cost_minor: int = Field(ge=0)
    shipping_and_customs_est_minor: int = Field(ge=0)
    ai_risk_score: int = Field(ge=0, le=100)
    confidence: Annotated[Decimal, Field(ge=0, le=1)]
    model_version: str
    computed_at: AwareDatetime


def total_cost_minor(offer: Offer, v: Valuation, s: Settings) -> int:
    shipping = Decimal(v.shipping_and_customs_est_minor) * (1 + s.import_cost_buffer_pct / HUNDRED)
    return offer.bid_price_usd_minor + v.ai_estimated_repair_cost_minor + to_int(shipping)


def approval_deadline(now: datetime, offer: Offer) -> datetime:
    """110's ten minutes, or less when the auction ends sooner (§14, gap 14)."""
    return min(now + APPROVAL_WINDOW, offer.auction_ends_at)


class AutoAuctionAI:
    code = "AUTO_AUCTION_AI"
    lifecycle = Lifecycle.INSTANT_PAY
    settings_schema = Settings
    offer_schema = Offer

    def evaluate(self, offer: Offer, settings: Settings, ctx: Context) -> Decision:
        v: Valuation | None = ctx.valuation
        if v is None or ctx.now is None:
            return decide([Condition("valuation_missing", False)])  # fail closed
        total = total_cost_minor(offer, v, settings)
        value = v.ai_estimated_market_value_minor
        by_discount = settings.min_discount_vs_market_pct is not None and Decimal(total) <= Decimal(value) * (
            1 - settings.min_discount_vs_market_pct / HUNDRED
        )
        profit = value - total
        by_profit = (
            settings.min_expected_profit_usd_minor is not None
            and profit >= settings.min_expected_profit_usd_minor
        )
        fresh = v.computed_at >= ctx.now - timedelta(minutes=settings.valuation_ttl_minutes)
        damage_ok = not {offer.primary_damage, offer.secondary_damage} & set(settings.blocked_damage_types)
        conditions = [
            Condition("lot_open", not offer.sold and offer.auction_ends_at > ctx.now, offer.lot_id),
            Condition("market", offer.market in settings.enabled_markets, offer.market),
            Condition(
                "profit", by_discount or by_profit, str(profit), f"≥{settings.min_expected_profit_usd_minor}"
            ),
            Condition(
                "risk",
                v.ai_risk_score <= settings.max_ai_risk_score,
                str(v.ai_risk_score),
                f"≤{settings.max_ai_risk_score}",
            ),
            Condition(
                "max_bid",
                offer.bid_price_usd_minor <= settings.max_bid_per_vehicle_usd_minor,
                str(offer.bid_price_usd_minor),
                f"≤{settings.max_bid_per_vehicle_usd_minor}",
            ),
            Condition("make", offer.make in settings.allowed_makes, offer.make),
            Condition("year", offer.year >= settings.min_year, str(offer.year), f"≥{settings.min_year}"),
            Condition("damage", damage_ok, f"{offer.primary_damage}/{offer.secondary_damage}"),
            Condition("title", offer.title in settings.allowed_title_types, offer.title),
            Condition("valuation_fresh", fresh, v.computed_at.isoformat()),
        ]
        # a low confidence is recorded, not a refusal: the bid goes to a person (§4.7)
        low_confidence = v.confidence < settings.min_ai_confidence
        conditions.append(Condition("confidence", True, str(v.confidence), f"≥{settings.min_ai_confidence}"))
        return decide(conditions, needs_human=low_confidence)

    def size(self, offer: Offer, settings: Settings, ctx: Context) -> Size:
        return Size(1, offer.bid_price_usd_minor, "USD")

    def score(self, offers: list[Offer], settings: Settings, ctx: Context) -> list[Scored]:
        """Lots ranked by expected profit (one valuation in ctx: the caller scores lot by lot)."""
        v: Valuation | None = ctx.valuation
        if v is None:
            return []
        ranked = sorted(
            offers, key=lambda o: -(v.ai_estimated_market_value_minor - total_cost_minor(o, v, settings))
        )
        return [
            Scored(o, Decimal(v.ai_estimated_market_value_minor - total_cost_minor(o, v, settings)))
            for o in ranked
        ]

    def revalidate(self, original: Size, fresh: Offer, settings: Settings, ctx: Context) -> Recheck:
        return recheck(self, original, fresh, settings, ctx)


PROFILE = AutoAuctionAI()
