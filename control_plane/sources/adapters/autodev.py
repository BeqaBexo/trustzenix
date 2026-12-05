"""auto.dev Listings API for car imports (ADR-0025): US dealer listings (free plan: 1 000 calls a month).
Copart and IAAI have no official API, so their lots stay a demo feed until a licensed source is signed."""

from __future__ import annotations

import re
from typing import Any

from control_plane.sources.domain import Offer, Query, SourceError, to_minor
from control_plane.sources.http import SafeHttp
from control_plane.sources.ports import FieldSpec, Provider
from control_plane.sources.text import clean

PROVIDER = Provider(
    code="autodev_listings",
    environments=("live",),
    fields=(FieldSpec("api_key", "secret"),),
    docs_url="https://docs.auto.dev/v2/products/vehicle-listings",
)
HOST = "api.auto.dev"
VIN = re.compile(r"^[A-HJ-NPR-Z0-9]{17}$")
KM_PER_MILE = 1.609344  # display conversion only, rounded to whole km below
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
FUELS = {
    "gasoline": "Petrol",
    "gas": "Petrol",
    "petrol": "Petrol",
    "diesel": "Diesel",
    "hybrid": "Hybrid",
    "plug-in hybrid": "Hybrid",
    "electric": "Electric",
}


class AutoDevListings:
    def __init__(self, environment: str, settings: dict[str, str], transport: Any = None) -> None:
        key = settings.get("api_key", "").strip()
        if not key:
            raise SourceError("needs_credentials")
        self.headers = {"Authorization": f"Bearer {key}"}
        self.http = SafeHttp(frozenset({HOST}), transport)

    async def search(self, query: Query) -> list[Offer]:
        if not query.make:
            return []
        params: dict[str, Any] = {
            "vehicle.make": query.make,
            "limit": min(query.limit, 20),
            "sort": "price.asc",
        }
        if query.models:
            params["vehicle.model"] = ",".join(query.models)
        if query.year_from or query.year_to:
            params["vehicle.year"] = f"{query.year_from or 1980}-{query.year_to or 2100}"
        body = await self.http.request("GET", f"https://{HOST}/listings", params=params, headers=self.headers)
        rows = body.get("data") if isinstance(body, dict) else None
        return [o for o in (offer(r) for r in rows or []) if o is not None]

    async def fetch(self, external_ref: str) -> Offer | None:
        vin = external_ref.removeprefix("AUTODEV-")
        if not VIN.match(vin):
            return None
        try:
            body = await self.http.request("GET", f"https://{HOST}/listings/{vin}", headers=self.headers)
        except SourceError as exc:
            if exc.code == "bad_request":  # 404: no active listing
                return None
            raise
        row = body.get("data") if isinstance(body, dict) else None
        if not isinstance(row, dict) or row.get("removedAt"):
            return None
        return offer(row)

    async def check(self) -> None:
        await self.http.request("GET", f"https://{HOST}/listings", params={"limit": 1}, headers=self.headers)


def offer(row: dict[str, Any]) -> Offer | None:
    vehicle, retail = row.get("vehicle") or {}, row.get("retailListing") or {}
    vin = str(row.get("vin") or vehicle.get("vin") or "")
    price = retail.get("price")
    if not VIN.match(vin) or price in (None, 0, "0"):
        return None
    make, model, year = clean(vehicle.get("make"), 40), clean(vehicle.get("model"), 60), vehicle.get("year")
    attrs: dict[str, Any] = {"make": make, "models": model, "market": "US_DEALER", "budget": str(price)}
    if isinstance(year, int):
        attrs["year"] = year
    if isinstance(retail.get("miles"), int):
        attrs["odometer_max_km"] = round(retail["miles"] * KM_PER_MILE)
    if color := COLORS.get(str(vehicle.get("exteriorColor") or "").lower()):
        attrs["colors"] = color
    if fuel := FUELS.get(str(vehicle.get("fuel") or "").lower()):
        attrs["fuel"] = fuel
    attrs["title_types"] = "CLEAN"  # retail dealer stock; salvage lots come from auctions
    attrs["run_condition"] = "RUN_AND_DRIVE"
    return Offer(
        external_ref=f"AUTODEV-{vin}",
        title=clean(f"{make} {model} {year or ''}".strip()),
        price_minor=to_minor(price),
        currency="USD",
        attrs=attrs,
        url=str(retail.get("vdp") or "")[:300] or None,
    )
