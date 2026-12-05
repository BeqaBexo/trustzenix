"""SOLANA_CRYPTO / CRYPTO_DIP_REVERSAL (spec v2.1 §4.6)."""

from __future__ import annotations

from decimal import Decimal
from typing import Any

import pytest
from pydantic import ValidationError

from control_plane.industries.contract import Context
from control_plane.industries.crypto_dip_reversal import PROFILE, Offer, Settings, dip, transfer_id

SOL_MINT = "So11111111111111111111111111111111111111112"
WALLET = "7xKXtg2CW87d97TXJSDpbD5jBkheTqA83TZRuJosgAsU"
BASE: dict[str, Any] = {
    "industry_24h_limit_minor": 300_000,
    "allowed_assets": [{"symbol": "SOL", "mint": SOL_MINT}],
    "uptrend": {"rule": "N_GREEN_CANDLES", "n": 3},
    "min_liquidity_usd_minor": 100_000_000,
    "min_volume_24h_usd_minor": 500_000_000,
    "order_amount_usd_minor": 20_000,
    "min_order_usd_minor": 5_000,
    "max_order_usd_minor": 50_000,
    "destination_wallet_address": WALLET,
}
S = Settings(**BASE)


def candles(*closes: str) -> list[dict]:
    out, prev = [], Decimal(closes[0])
    for c in map(Decimal, closes):
        out.append({"open": prev, "high": max(prev, c), "low": min(prev, c), "close": c})
        prev = c
    return out


DIP = candles("100", "98", "96", "94", "95", "96.5", "97.5")  # −6 % then +3.7 % on three green candles


def offer(series: list[dict] = DIP, **kw: Any) -> Offer:
    data = {
        "symbol": "SOL",
        "mint": SOL_MINT,
        "candles": series,
        "liquidity_usd_minor": 200_000_000,
        "volume_24h_usd_minor": 900_000_000,
        "expected_slippage_pct": "0.4",
        "signal_price": "97.5",
        "execution_price": "98",
    }
    return Offer(**(data | kw))


def test_a_dip_and_a_confirmed_rebound_buy() -> None:
    assert dip([offer().candles[i] for i in range(7)]) == (Decimal("6.00"), Decimal("3.72"))
    assert PROFILE.evaluate(offer(), S, Context()).buy


@pytest.mark.parametrize(
    ("change", "reason"),
    [
        ({"mint": "FakeMint1111111111111111111111111111111111"}, "asset"),  # same symbol, other token
        ({"candles": candles("100", "97", "96", "97", "97.5", "98", "98.2")}, "drop"),  # only 4 %
        ({"candles": candles("100", "94", "94.5", "94.6", "94.7")}, "rebound"),  # +0.7 %
        ({"candles": candles("100", "94", "96", "95.5", "97.5")}, "uptrend"),  # a red candle
        ({"expected_slippage_pct": "1.2"}, "slippage"),
        ({"execution_price": "100"}, "price_drift"),  # 2.56 % above the signal
        ({"liquidity_usd_minor": 1}, "liquidity"),
    ],
)
def test_each_guard_blocks_with_its_reason(change: dict, reason: str) -> None:
    assert PROFILE.evaluate(offer(**change), S, Context()).reason == reason


def test_amount_is_fixed_or_a_clipped_share_of_the_free_limit() -> None:
    assert PROFILE.size(offer(), S, Context()).amount_minor == 20_000
    share = Settings(**BASE | {"order_amount_usd_minor": None, "pct_of_free_limit": "50"})
    rate = {"USD": Decimal("2.70")}
    assert (
        PROFILE.size(offer(), share, Context(fx_to_gel=rate, free_limit_minor=81_000)).amount_minor == 15_000
    )
    assert (
        PROFILE.size(offer(), share, Context(fx_to_gel=rate, free_limit_minor=1_000)).amount_minor == 5_000
    )  # min
    unknown = PROFILE.size(offer(), share, Context())
    assert (unknown.qty, unknown.reason) == (0, "free_limit_unknown")  # fail closed


def test_one_transfer_id_per_purchase() -> None:
    assert transfer_id("tx-1") == transfer_id("tx-1") != transfer_id("tx-2")


@pytest.mark.parametrize(
    ("change", "error"),
    [
        ({"pct_of_free_limit": "10"}, "amount_rule_exactly_one"),
        ({"min_order_usd_minor": 60_000}, "min_order_above_max"),
        ({"destination_wallet_address": "0xNotSolana"}, "wallet_address_format"),
        ({"allowed_assets": [{"symbol": "SOL", "mint": "short"}]}, "mint_format"),
        ({"uptrend": {"rule": "SMA_CROSS", "short": 20, "long": 5}}, "sma_short_not_below_long"),
    ],
)
def test_a_bad_config_is_refused(change: dict, error: str) -> None:
    with pytest.raises(ValidationError, match=error):
        Settings(**BASE | change)
