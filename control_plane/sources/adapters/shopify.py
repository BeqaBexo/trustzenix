"""Shopify Storefront API (GraphQL) for fashion stores (ADR-0025).

test: mock.shop, Shopify's official mock store (no key). live: the store's own `*.myshopify.com` domain,
with an optional public Storefront token. A product becomes one offer: lowest available variant price, sizes
and colours from the variant options. A retail store sells new goods, so condition = NEW_ORIGINAL.
"""

from __future__ import annotations

import re
from typing import Any

from control_plane.sources.domain import Offer, Query, SourceError, currency, to_minor
from control_plane.sources.http import SafeHttp
from control_plane.sources.ports import FieldSpec, Provider
from control_plane.sources.text import clean, code

API_VERSION = "2025-01"
SHOP = re.compile(r"^[a-z0-9][a-z0-9-]{0,60}\.myshopify\.com$")
PROVIDER = Provider(
    code="shopify_storefront",
    environments=("test", "live"),
    fields=(
        FieldSpec("shop_domain", "text", True, ("live",), SHOP.pattern),
        FieldSpec("storefront_token", "secret", False, ("live",)),
    ),
    docs_url="https://shopify.dev/docs/api/storefront",
    test_environments=frozenset({"test"}),
)
COLORS = {
    "white": "WHITE",
    "black": "BLACK",
    "silver": "SILVER",
    "gray": "GRAY",
    "grey": "GRAY",
    "blue": "BLUE",
    "red": "RED",
    "green": "GREEN",
    "beige": "BEIGE",
}
SIZES = {"x-small": "XS", "extra small": "XS", "small": "S", "medium": "M", "large": "L", "x-large": "XL",
         "extra large": "XL", "xx-large": "XXL"}  # fmt: skip
CATEGORY_WORDS = (
    ("FOOTWEAR", ("shoe", "sneaker", "boot", "slide", "sandal", "trainer")),
    ("OUTERWEAR", ("jacket", "coat", "parka", "hoodie")),
    ("ACCESSORY", ("bag", "cap", "hat", "belt", "sock", "scarf")),
    ("APPAREL", ("shirt", "tee", "pant", "short", "dress", "sweat", "jean", "skirt")),
)
_PRODUCT = """
  id title vendor productType handle onlineStoreUrl
  variants(first: 50) { edges { node { availableForSale price { amount currencyCode }
    selectedOptions { name value } } } }
"""
SEARCH = "query($q: String!, $n: Int!) { products(first: $n, query: $q) { edges { node {" + _PRODUCT + "}}}}"
ONE = "query($id: ID!) { node(id: $id) { ... on Product {" + _PRODUCT + "} } }"


class ShopifyStorefront:
    def __init__(self, environment: str, settings: dict[str, str], transport: Any = None) -> None:
        if environment == "live":
            domain = settings.get("shop_domain", "").strip().lower()
            if not SHOP.match(domain):
                raise SourceError("invalid_settings", "shop_domain")
            self.url = f"https://{domain}/api/{API_VERSION}/graphql.json"
            self.headers = {"Content-Type": "application/json"}
            if token := settings.get("storefront_token", "").strip():
                self.headers["X-Shopify-Storefront-Access-Token"] = token
            self.http = SafeHttp(frozenset({domain}), transport)
        else:
            self.url, self.headers = "https://mock.shop/api", {"Content-Type": "application/json"}
            self.http = SafeHttp(frozenset({"mock.shop"}), transport)

    async def _ask(self, query: str, variables: dict[str, Any]) -> dict[str, Any]:
        body = await self.http.request(
            "POST", self.url, json={"query": query, "variables": variables}, headers=self.headers
        )
        if not isinstance(body, dict) or body.get("errors") or not isinstance(body.get("data"), dict):
            raise SourceError("bad_response", "graphql errors")
        return body["data"]

    async def search(self, query: Query) -> list[Offer]:
        words = " ".join(w for w in (query.brand or "", query.text) if w).strip() or "*"
        data = await self._ask(SEARCH, {"q": words[:100], "n": max(1, min(query.limit, 50))})
        edges = (data.get("products") or {}).get("edges") or []
        return [o for o in (offer(e.get("node") or {}) for e in edges) if o is not None]

    async def fetch(self, external_ref: str) -> Offer | None:
        product_id = external_ref.removeprefix("SHOP-")
        if not product_id.isdigit():
            return None
        data = await self._ask(ONE, {"id": f"gid://shopify/Product/{product_id}"})
        return offer(data.get("node") or {})

    async def check(self) -> None:
        await self._ask(SEARCH, {"q": "*", "n": 1})


def offer(node: dict[str, Any]) -> Offer | None:
    """One product → one offer; None when nothing is for sale."""
    variants = [e.get("node") or {} for e in ((node.get("variants") or {}).get("edges") or [])]
    live = [v for v in variants if v.get("availableForSale")]
    if not live or not str(node.get("id", "")).startswith("gid://shopify/Product/"):
        return None
    cheapest = min(live, key=lambda v: to_minor(v["price"]["amount"]))
    sizes = [SIZES.get(x.lower(), x) for x in _options(live, "size")]  # the journal writes S, M, L or 40, 41
    colors = sorted({COLORS[c.lower()] for c in _options(live, "color") if c.lower() in COLORS})
    title = clean(node.get("title"))
    attrs: dict[str, Any] = {
        "name": title,
        "brand": clean(node.get("vendor"), 60),
        "condition": "NEW_ORIGINAL",
        "size_run": sizes,
        "colors": colors,
        "max_unit_price": str(cheapest["price"]["amount"]),
    }
    if category := _category(f"{node.get('productType', '')} {title}"):
        attrs["category"] = category
    return Offer(
        external_ref="SHOP-" + str(node["id"]).rsplit("/", 1)[-1],
        title=title,
        price_minor=to_minor(cheapest["price"]["amount"]),
        currency=currency(cheapest["price"]["currencyCode"]),
        attrs={k: v for k, v in attrs.items() if v not in ("", [], None)},
        url=str(node.get("onlineStoreUrl") or "")[:300] or None,
    )


def _options(variants: list[dict[str, Any]], name: str) -> list[str]:
    seen: list[str] = []
    for v in variants:
        for opt in v.get("selectedOptions") or []:
            value = code(opt.get("value"))
            if str(opt.get("name", "")).lower() == name and value and value not in seen:
                seen.append(value)
    return seen


def _category(text: str) -> str | None:
    low = text.lower()
    return next((cat for cat, words in CATEGORY_WORDS if any(w in low for w in words)), None)
