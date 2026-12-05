"""Recorded-shape answers of the real providers (ADR-0025), served by an httpx MockTransport."""

from __future__ import annotations

import json
from collections.abc import Callable
from typing import Any

import httpx


def product(
    pid: int, title: str, price: str, currency: str = "GEL", sizes: tuple[str, ...] = ("40", "41")
) -> dict:
    return {
        "id": f"gid://shopify/Product/{pid}",
        "title": title,
        "vendor": "Nike",
        "productType": "Shoes",
        "handle": title.lower().replace(" ", "-"),
        "onlineStoreUrl": f"https://mock.shop/products/{pid}",
        "variants": {
            "edges": [
                {
                    "node": {
                        "availableForSale": True,
                        "price": {"amount": price, "currencyCode": currency},
                        "selectedOptions": [
                            {"name": "Size", "value": s},
                            {"name": "Color", "value": "White"},
                        ],
                    }
                }
                for s in sizes
            ]
        },
    }


class Shop:
    """mock.shop's GraphQL: `products` lists, `node` fetches one; `gone` ids answer null."""

    def __init__(self, products: list[dict]) -> None:
        self.products = products
        self.gone: set[str] = set()
        self.calls: list[str] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        if request.url.host == "dummyjson.com":  # the auto-connected catalogue is not under test here
            return httpx.Response(404)
        self.calls.append(request.url.host)
        body = json.loads(request.content)
        if "node(id" in body["query"]:
            pid = body["variables"]["id"]
            found = next((p for p in self.products if p["id"] == pid and pid not in self.gone), None)
            return httpx.Response(200, json={"data": {"node": found}})
        return httpx.Response(
            200, json={"data": {"products": {"edges": [{"node": p} for p in self.products]}}}
        )


def transport(handler: Callable[[httpx.Request], Any]) -> httpx.MockTransport:
    return httpx.MockTransport(handler)
