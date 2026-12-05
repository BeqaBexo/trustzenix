"""CRYPTO_DIP_REVERSAL (spec v2.1 §4.6): buy an allowed asset after a dip and a confirmed rebound, then move
it to the company's wallet as a separate step. Assets match by symbol AND mint (a symbol can be faked)."""

from __future__ import annotations

import re
from decimal import Decimal
from itertools import pairwise
from typing import Annotated, Literal

from pydantic import Field, field_validator, model_validator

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
    pct,
    recheck,
    to_int,
)

BASE58 = re.compile(r"^[1-9A-HJ-NP-Za-km-z]{32,44}$")
Pct = Annotated[Decimal, Field(ge=0, le=100)]


class Asset(Strict):
    symbol: str = Field(min_length=1, max_length=12)
    mint: str

    @field_validator("mint")
    @classmethod
    def _mint(cls, v: str) -> str:
        if not BASE58.match(v):
            raise ValueError("mint_format")
        return v


class Uptrend(Strict):
    rule: Literal["SMA_CROSS", "N_GREEN_CANDLES", "HIGHER_LOWS"] = "SMA_CROSS"
    short: int = Field(default=5, ge=2)  # SMA_CROSS
    long: int = Field(default=20, ge=3)
    n: int = Field(default=3, ge=2)  # N_GREEN_CANDLES / HIGHER_LOWS

    @model_validator(mode="after")
    def _periods(self) -> Uptrend:
        if self.rule == "SMA_CROSS" and self.short >= self.long:
            raise ValueError("sma_short_not_below_long")
        return self


class Settings(Strict):
    industry_24h_limit_minor: int = Field(gt=0)
    allowed_assets: list[Asset] = Field(min_length=1)
    min_drop_pct: Pct = Decimal(5)
    lookback_window_minutes: int = Field(default=60, ge=5, le=1440)
    min_rebound_pct: Pct = Decimal("1.5")
    uptrend: Uptrend = Uptrend()
    max_slippage_pct: Pct = Decimal(1)
    max_price_drift_pct: Pct = Decimal(2)
    min_liquidity_usd_minor: int = Field(gt=0)
    min_volume_24h_usd_minor: int = Field(gt=0)
    order_amount_usd_minor: int | None = Field(default=None, gt=0)
    pct_of_free_limit: Annotated[Decimal, Field(gt=0, le=100)] | None = None
    min_order_usd_minor: int = Field(gt=0)
    max_order_usd_minor: int = Field(gt=0)
    destination_wallet_address: str
    max_network_fee_usd_minor: int = Field(default=5, ge=0)
    auto_transfer_to_wallet: bool = True

    @field_validator("destination_wallet_address")
    @classmethod
    def _address(cls, v: str) -> str:
        if not BASE58.match(v):
            raise ValueError("wallet_address_format")
        return v

    @model_validator(mode="after")
    def _consistent(self) -> Settings:
        if (self.order_amount_usd_minor is None) == (self.pct_of_free_limit is None):
            raise ValueError("amount_rule_exactly_one")
        if self.min_order_usd_minor > self.max_order_usd_minor:
            raise ValueError("min_order_above_max")
        return self


class Candle(Strict):
    open: Decimal = Field(gt=0)
    high: Decimal = Field(gt=0)
    low: Decimal = Field(gt=0)
    close: Decimal = Field(gt=0)


class Offer(Strict):
    """A market snapshot from MarketDataPort: one-minute candles, oldest first, plus the exchange's quote."""

    symbol: str
    mint: str
    candles: list[Candle] = Field(min_length=2)
    liquidity_usd_minor: int = Field(ge=0)
    volume_24h_usd_minor: int = Field(ge=0)
    expected_slippage_pct: Decimal = Field(ge=0)
    signal_price: Decimal = Field(gt=0)
    execution_price: Decimal = Field(gt=0)


def _sma(values: list[Decimal], n: int) -> Decimal:
    return sum(values[-n:], Decimal(0)) / n


def uptrend_ok(candles: list[Candle], u: Uptrend) -> bool:
    closes = [c.close for c in candles]
    if u.rule == "SMA_CROSS":
        return len(closes) >= u.long and _sma(closes, u.short) > _sma(closes, u.long)
    if len(candles) < u.n + 1:
        return False
    tail = candles[-(u.n + 1) :]
    if u.rule == "N_GREEN_CANDLES":
        return all(c.close > c.open for c in tail[1:])
    return all(b.low > a.low for a, b in pairwise(tail))  # HIGHER_LOWS


def dip(candles: list[Candle]) -> tuple[Decimal, Decimal]:
    """(drop from the peak before the low, rebound from the low to the last close), both in percent."""
    low_i = min(range(len(candles)), key=lambda i: candles[i].low)
    low = candles[low_i].low
    peak = max(c.high for c in candles[: low_i + 1])
    return pct(peak - low, peak), pct(candles[-1].close - low, low)


class CryptoDipReversal:
    code = "CRYPTO_DIP_REVERSAL"
    lifecycle = Lifecycle.INSTANT_WALLET_TRANSFER
    settings_schema = Settings
    offer_schema = Offer

    def evaluate(self, offer: Offer, settings: Settings, ctx: Context) -> Decision:
        allowed = any(a.symbol == offer.symbol and a.mint == offer.mint for a in settings.allowed_assets)
        window = offer.candles[-settings.lookback_window_minutes :]
        drop, rebound = dip(window)
        drift = pct(offer.execution_price - offer.signal_price, offer.signal_price)
        return decide(
            [
                Condition("asset", allowed, f"{offer.symbol}:{offer.mint[:6]}…"),
                Condition(
                    "liquidity",
                    offer.liquidity_usd_minor >= settings.min_liquidity_usd_minor,
                    str(offer.liquidity_usd_minor),
                    f"≥{settings.min_liquidity_usd_minor}",
                ),
                Condition(
                    "volume",
                    offer.volume_24h_usd_minor >= settings.min_volume_24h_usd_minor,
                    str(offer.volume_24h_usd_minor),
                    f"≥{settings.min_volume_24h_usd_minor}",
                ),
                Condition("drop", drop >= settings.min_drop_pct, f"{drop}%", f"≥{settings.min_drop_pct}%"),
                Condition(
                    "rebound",
                    rebound >= settings.min_rebound_pct,
                    f"{rebound}%",
                    f"≥{settings.min_rebound_pct}%",
                ),
                Condition("uptrend", uptrend_ok(window, settings.uptrend), settings.uptrend.rule),
                Condition(
                    "slippage",
                    offer.expected_slippage_pct <= settings.max_slippage_pct,
                    f"{offer.expected_slippage_pct}%",
                    f"≤{settings.max_slippage_pct}%",
                ),
                Condition(
                    "price_drift",
                    drift <= settings.max_price_drift_pct,
                    f"{drift}%",
                    f"≤{settings.max_price_drift_pct}%",
                ),
            ]
        )

    def size(self, offer: Offer, settings: Settings, ctx: Context) -> Size:
        """USD amount: fixed, or a share of the free 24 h limit (GEL → USD at the stored rate), clipped."""
        if settings.order_amount_usd_minor is not None:
            amount = settings.order_amount_usd_minor
        else:
            rate = ctx.fx_to_gel.get("USD")
            if ctx.free_limit_minor is None or not rate or settings.pct_of_free_limit is None:
                return Size(0, 0, "USD", "free_limit_unknown")  # fail closed
            amount = to_int(Decimal(ctx.free_limit_minor) * settings.pct_of_free_limit / HUNDRED / rate)
        amount = min(max(amount, settings.min_order_usd_minor), settings.max_order_usd_minor)
        return Size(1, amount, "USD")

    def score(self, offers: list[Offer], settings: Settings, ctx: Context) -> list[Scored]:
        """Passing signals only, the strongest rebound first."""
        scored = [
            (dip(o.candles[-settings.lookback_window_minutes :])[1], o)
            for o in offers
            if self.evaluate(o, settings, ctx).buy
        ]
        scored.sort(key=lambda t: -t[0])
        return [Scored(o, r) for r, o in scored]

    def revalidate(self, original: Size, fresh: Offer, settings: Settings, ctx: Context) -> Recheck:
        return recheck(self, original, fresh, settings, ctx)


def transfer_id(transaction_id: str) -> str:
    """One transfer per purchase (§4.6): retries reuse the id, so the asset can never move twice."""
    import hashlib

    return hashlib.sha256(f"{transaction_id}transfer".encode()).hexdigest()[:32]


PROFILE = CryptoDipReversal()
