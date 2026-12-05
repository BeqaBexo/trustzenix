"""Which code talks to which provider (ADR-0025). The adapters a company sees are database rows
(`agent_adapters.provider`); this maps a provider code to its definition and class. Hosts are fixed in
code."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from control_plane.sources.adapters import autodev, catalog, crypto, ebay, shopify
from control_plane.sources.domain import SourceError
from control_plane.sources.ports import Provider, SourcePort

Factory = Callable[..., SourcePort]

PROVIDERS: dict[str, tuple[Provider, Factory]] = {
    shopify.PROVIDER.code: (shopify.PROVIDER, shopify.ShopifyStorefront),
    ebay.PROVIDER.code: (ebay.PROVIDER, ebay.EbayBrowse),
    crypto.BINANCE.code: (crypto.BINANCE, crypto.BinanceSpot),
    crypto.COINGECKO.code: (crypto.COINGECKO, crypto.CoinGecko),
    autodev.PROVIDER.code: (autodev.PROVIDER, autodev.AutoDevListings),
    catalog.PROVIDER.code: (catalog.PROVIDER, catalog.JsonCatalog),
}


def provider(code: str | None) -> Provider | None:
    found = PROVIDERS.get(code or "")
    return found[0] if found else None


def build(
    code: str,
    environment: str,
    values: dict[str, str],
    transport: Any = None,
    config: dict[str, Any] | None = None,
) -> SourcePort:
    """An adapter for a company's connection; SourceError when the settings are incomplete."""
    found = PROVIDERS.get(code)
    if found is None:
        raise SourceError("invalid_settings", "unknown provider")
    spec, factory = found
    if environment not in spec.environments:
        raise SourceError("invalid_settings", "environment")
    missing = [f.key for f in spec.fields_for(environment) if f.required and not values.get(f.key)]
    if missing:
        raise SourceError("needs_credentials", ", ".join(missing))
    if spec.configurable:
        return factory(environment, values, transport, config=config)
    return factory(environment, values, transport)
