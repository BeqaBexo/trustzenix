"""eBay Browse API for imports from the US / EU (ADR-0025).

sandbox: api.sandbox.ebay.com (static mock data), live: api.ebay.com. An application token comes from the
OAuth client-credentials grant and is cached in memory until shortly before it expires (never stored, never
logged).
"""

from __future__ import annotations

import base64
import hashlib
import time
from typing import Any

from control_plane.sources.domain import Offer, Query, SourceError, currency, to_minor
from control_plane.sources.http import SafeHttp
from control_plane.sources.ports import FieldSpec, Provider
from control_plane.sources.text import clean, code

PROVIDER = Provider(
    code="ebay_browse",
    environments=("sandbox", "live"),
    fields=(
        FieldSpec("client_id", "secret"),
        FieldSpec("client_secret", "secret"),
        FieldSpec(
            "marketplace", "choice", True, options=("EBAY_US", "EBAY_DE", "EBAY_GB", "EBAY_IT", "EBAY_FR")
        ),
    ),
    docs_url="https://developer.ebay.com/api-docs/buy/browse/overview.html",
    test_environments=frozenset({"sandbox"}),
)
HOSTS = {"sandbox": "api.sandbox.ebay.com", "live": "api.ebay.com"}
SCOPE = "https://api.ebay.com/oauth/api_scope"
EU = frozenset(
    [
        "AT",
        "BE",
        "BG",
        "HR",
        "CY",
        "CZ",
        "DK",
        "EE",
        "FI",
        "FR",
        "DE",
        "GR",
        "HU",
        "IE",
        "IT",
        "LV",
        "LT",
        "LU",
        "MT",
        "NL",
        "PL",
        "PT",
        "RO",
        "SK",
        "SI",
        "ES",
        "SE",
    ]
)
_TOKENS: dict[str, tuple[str, float]] = {}  # hash(env, client id, secret) → (token, expires at)


class EbayBrowse:
    def __init__(self, environment: str, settings: dict[str, str], transport: Any = None) -> None:
        self.client_id = settings.get("client_id", "").strip()
        self.client_secret = settings.get("client_secret", "").strip()
        if not self.client_id or not self.client_secret:
            raise SourceError("needs_credentials")
        self.marketplace = settings.get("marketplace") or "EBAY_US"
        if self.marketplace not in PROVIDER.fields[2].options:
            raise SourceError("invalid_settings", "marketplace")
        self.host = HOSTS["live" if environment == "live" else "sandbox"]
        self.http = SafeHttp(frozenset({self.host}), transport)
        self.cache_key = hashlib.sha256(
            f"{self.host}|{self.client_id}|{self.client_secret}".encode()
        ).hexdigest()

    async def _token(self) -> str:
        cached = _TOKENS.get(self.cache_key)
        if cached and cached[1] > time.monotonic():
            return cached[0]
        basic = base64.b64encode(f"{self.client_id}:{self.client_secret}".encode()).decode()
        body = await self.http.request(
            "POST",
            f"https://{self.host}/identity/v1/oauth2/token",
            data={"grant_type": "client_credentials", "scope": SCOPE},
            headers={"Authorization": f"Basic {basic}"},
        )
        token = body.get("access_token") if isinstance(body, dict) else None
        if not token:
            raise SourceError("unauthorized")
        _TOKENS[self.cache_key] = (
            str(token),
            time.monotonic() + max(60, int(body.get("expires_in", 7200))) - 60,
        )
        return str(token)

    async def _get(self, path: str, params: dict[str, Any] | None = None) -> Any:
        headers = {
            "Authorization": f"Bearer {await self._token()}",
            "X-EBAY-C-MARKETPLACE-ID": self.marketplace,
        }
        return await self.http.request("GET", f"https://{self.host}{path}", params=params, headers=headers)

    async def search(self, query: Query) -> list[Offer]:
        words = " ".join(w for w in (query.brand or "", query.text) if w).strip()
        if not words:
            return []
        body = await self._get(
            "/buy/browse/v1/item_summary/search", {"q": words[:100], "limit": min(query.limit, 50)}
        )
        items = (body.get("itemSummaries") or []) if isinstance(body, dict) else []
        return [o for o in (offer(i, query.brand) for i in items) if o is not None]

    async def fetch(self, external_ref: str) -> Offer | None:
        item_id = external_ref.removeprefix("EBAY-")
        if not item_id or not all(ch.isalnum() or ch == "|" for ch in item_id):
            return None
        try:
            item = await self._get(f"/buy/browse/v1/item/{item_id}")
        except SourceError as exc:
            if exc.code == "bad_request":  # 404: the listing ended
                return None
            raise
        stock = [a.get("estimatedAvailabilityStatus") for a in item.get("estimatedAvailabilities") or []]
        if stock and all(s == "OUT_OF_STOCK" for s in stock):
            return None
        return offer(item, None)

    async def check(self) -> None:
        await self._token()


def offer(item: dict[str, Any], brand: str | None) -> Offer | None:
    price = item.get("price") or {}
    if not item.get("itemId") or price.get("value") is None:
        return None
    title = clean(item.get("title"))
    condition = str(item.get("condition") or "").lower()
    quality = "NEW" if condition.startswith("new") else "REFURBISHED" if "refurb" in condition else "GRADE_B"
    country = code((item.get("itemLocation") or {}).get("country"), 2).upper()
    region = "US" if country == "US" else "CN" if country in ("CN", "HK") else "EU" if country in EU else None
    attrs: dict[str, Any] = {"name": title, "quality_grade": quality, "max_unit_price": str(price["value"])}
    if region:
        attrs["regions"] = region
    if brand and brand.lower() in title.lower():
        attrs["brand"] = brand
    return Offer(
        external_ref="EBAY-" + "".join(ch for ch in str(item["itemId"])[:80] if ch.isalnum() or ch == "|"),
        title=title,
        price_minor=to_minor(price["value"]),
        currency=currency(price.get("currency")),
        attrs=attrs,
        url=str(item.get("itemWebUrl") or "")[:300] or None,
    )
