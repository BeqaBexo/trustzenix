"""Crypto market data for the dip-and-reversal industry (ADR-0025): Binance Spot klines (testnet or live,
public market data, no key) and CoinGecko simple price (keyless pool or a Demo key). An offer is "this asset
at this price now", with the 24 h drop from the high and the rebound from the low the rules use."""

from __future__ import annotations

from decimal import Decimal
from typing import Any

from control_plane.sources.domain import Offer, Query, SourceError, decimal, to_minor
from control_plane.sources.http import SafeHttp
from control_plane.sources.ports import FieldSpec, Provider

BINANCE = Provider(
    code="binance_spot",
    environments=("testnet", "live"),
    docs_url="https://developers.binance.com/docs/binance-spot-api-docs/rest-api",
    test_environments=frozenset({"testnet"}),
)
BINANCE_HOSTS = {"testnet": "testnet.binance.vision", "live": "data-api.binance.vision"}
COINGECKO = Provider(
    code="coingecko",
    environments=("public",),
    fields=(FieldSpec("api_key", "secret", required=False),),
    docs_url="https://docs.coingecko.com/",
)
COINGECKO_IDS = {"SOL": "solana", "USDC": "usd-coin", "BTC": "bitcoin", "ETH": "ethereum"}
PAIRS = {"SOL": "SOLUSDT", "BTC": "BTCUSDT", "ETH": "ETHUSDT", "USDC": "USDCUSDT"}
HUNDRED = Decimal(100)


def _pct(part: Decimal, whole: Decimal) -> str:
    return str((part / whole * HUNDRED).quantize(Decimal("0.01"))) if whole else "0"


def _asset_offer(source: str, asset: str, price: Decimal, extra: dict[str, Any]) -> Offer:
    if price <= 0:
        raise SourceError("bad_response", "price must be positive")
    return Offer(
        external_ref=f"{source}-{asset}",
        title=f"{asset} / USD",
        price_minor=to_minor(price),
        currency="USD",
        attrs={"asset": asset, "limit_price": str(price.quantize(Decimal("0.01")))} | extra,
    )


class BinanceSpot:
    def __init__(self, environment: str, settings: dict[str, str], transport: Any = None) -> None:
        self.host = BINANCE_HOSTS["live" if environment == "live" else "testnet"]
        self.http = SafeHttp(frozenset({self.host}), transport)

    async def _offer(self, asset: str) -> Offer | None:
        pair = PAIRS.get(asset)
        if pair is None:
            return None
        rows = await self.http.request(
            "GET",
            f"https://{self.host}/api/v3/klines",
            params={"symbol": pair, "interval": "1h", "limit": 24},
        )
        if not isinstance(rows, list) or not rows:
            raise SourceError("bad_response", "no klines")
        highs = [decimal(r[2]) for r in rows]
        lows = [decimal(r[3]) for r in rows]
        last = decimal(rows[-1][4])
        high, low = max(highs), min(lows)
        return _asset_offer(
            "BINANCE",
            asset,
            last,
            {"drop_pct": _pct(high - last, high), "rebound_pct": _pct(last - low, low)},
        )

    async def search(self, query: Query) -> list[Offer]:
        found = await self._offer(query.asset) if query.asset else None
        return [found] if found else []

    async def fetch(self, external_ref: str) -> Offer | None:
        return await self._offer(external_ref.removeprefix("BINANCE-"))

    async def check(self) -> None:
        await self.http.request("GET", f"https://{self.host}/api/v3/ping")


class CoinGecko:
    HOST = "api.coingecko.com"

    def __init__(self, environment: str, settings: dict[str, str], transport: Any = None) -> None:
        key = settings.get("api_key", "").strip()
        self.headers = {"x-cg-demo-api-key": key} if key else {}
        self.http = SafeHttp(frozenset({self.HOST}), transport)

    async def _offer(self, asset: str) -> Offer | None:
        coin = COINGECKO_IDS.get(asset)
        if coin is None:
            return None
        body = await self.http.request(
            "GET",
            f"https://{self.HOST}/api/v3/simple/price",
            params={"ids": coin, "vs_currencies": "usd", "include_24hr_change": "true"},
            headers=self.headers,
        )
        row = body.get(coin) if isinstance(body, dict) else None
        if not isinstance(row, dict) or row.get("usd") is None:
            return None
        change = decimal(row.get("usd_24h_change") or 0).quantize(Decimal("0.01"))
        return _asset_offer("COINGECKO", asset, decimal(row["usd"]), {"change_24h_pct": str(change)})

    async def search(self, query: Query) -> list[Offer]:
        found = await self._offer(query.asset) if query.asset else None
        return [found] if found else []

    async def fetch(self, external_ref: str) -> Offer | None:
        return await self._offer(external_ref.removeprefix("COINGECKO-"))

    async def check(self) -> None:
        await self.http.request("GET", f"https://{self.HOST}/api/v3/ping", headers=self.headers)
