"""IMPORT_LANDED_COST (spec v2.1 §4.5): whitelisted SKUs only, from the region with the best margin.

landed_cost(r) = item_price × fx × (1 + fx_buffer) + shipping + (item_price_gel + shipping) × duty
margin(r)      = (expected_sale_price − landed_cost) / expected_sale_price
"""

from __future__ import annotations

from decimal import Decimal
from typing import Annotated, Literal

from pydantic import Field, model_validator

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
    floor_div,
    pct,
    recheck,
    to_int,
)

Region = Literal["EU", "US", "CN"]


class Product(Strict):
    sku: str = Field(min_length=1)
    product_name: str = Field(min_length=1)
    target_landed_cost_minor: int = Field(gt=0)
    expected_sale_price_minor: int = Field(gt=0)
    weight_kg: Decimal | None = Field(default=None, gt=0)
    min_margin_pct: Annotated[Decimal, Field(ge=0, le=100)]
    moq: int = Field(ge=1)
    max_qty: int = Field(ge=1)
    max_qty_per_run: int = Field(ge=1)
    max_budget_per_sku_minor: int = Field(gt=0)

    @model_validator(mode="after")
    def _consistent(self) -> Product:
        if self.moq > self.max_qty:
            raise ValueError("moq_above_max_qty")
        if self.expected_sale_price_minor <= self.target_landed_cost_minor:
            raise ValueError("sale_price_not_above_target")
        if self.max_budget_per_sku_minor < self.moq * self.target_landed_cost_minor:
            raise ValueError("budget_below_moq")
        return self


class RegionSettings(Strict):
    region: Region
    enabled: bool
    shipping_cost_per_kg_minor: int | None = Field(default=None, ge=0)
    shipping_flat_minor: int | None = Field(default=None, ge=0)
    duty_tax_pct: Annotated[Decimal, Field(ge=0, le=100)]
    fx_rate_buffer_pct: Annotated[Decimal, Field(ge=0, le=20)] = Decimal(3)
    priority: int = Field(ge=1, le=3)

    @model_validator(mode="after")
    def _shipping(self) -> RegionSettings:
        if self.shipping_cost_per_kg_minor is None and self.shipping_flat_minor is None:
            raise ValueError("shipping_missing")
        return self


class Settings(Strict):
    industry_24h_limit_minor: int = Field(gt=0)
    products: list[Product] = Field(min_length=1)
    regions: list[RegionSettings] = Field(min_length=1)
    recheck_landed_cost_on_retry: Literal[True] = True  # always on and locked (§14, gap 1)

    @model_validator(mode="after")
    def _consistent(self) -> Settings:
        if len({p.sku for p in self.products}) != len(self.products):
            raise ValueError("duplicate_sku")
        if not any(r.enabled for r in self.regions):
            raise ValueError("no_region_enabled")
        if len({r.region for r in self.regions}) != len(self.regions):
            raise ValueError("duplicate_region")
        if len({r.priority for r in self.regions}) != len(self.regions):
            raise ValueError("duplicate_priority")
        for p in self.products:
            per_kg = any(r.enabled and r.shipping_flat_minor is None for r in self.regions)
            if per_kg and p.weight_kg is None:
                raise ValueError("weight_missing")
        return self

    def product(self, sku: str) -> Product | None:
        return next((p for p in self.products if p.sku == sku), None)

    def region(self, code: str) -> RegionSettings | None:
        return next((r for r in self.regions if r.region == code), None)


class Offer(Strict):
    sku: str
    region: Region
    item_price_minor: int = Field(gt=0)  # in `currency`
    currency: str = Field(min_length=3, max_length=3)
    stock: int = Field(ge=0)


def landed_cost_minor(offer: Offer, product: Product, region: RegionSettings, ctx: Context) -> int:
    """GEL tetri; raises when the exchange rate is unknown (fail closed: no rate, no purchase)."""
    rate = Decimal(1) if offer.currency == "GEL" else ctx.fx_to_gel[offer.currency]
    item = Decimal(offer.item_price_minor) * rate
    with_buffer = item * (1 + region.fx_rate_buffer_pct / HUNDRED)
    if region.shipping_flat_minor is not None:
        shipping = Decimal(region.shipping_flat_minor)
    else:
        shipping = Decimal(region.shipping_cost_per_kg_minor or 0) * (product.weight_kg or Decimal(0))
    duty = (item + shipping) * region.duty_tax_pct / HUNDRED
    return to_int(with_buffer + shipping + duty)


def margin_pct(landed: int, product: Product) -> Decimal:
    return pct(product.expected_sale_price_minor - landed, product.expected_sale_price_minor)


class ImportLandedCost:
    code = "IMPORT_LANDED_COST"
    lifecycle = Lifecycle.INSTANT_PAY
    settings_schema = Settings
    offer_schema = Offer

    def evaluate(self, offer: Offer, settings: Settings, ctx: Context) -> Decision:
        product, region = settings.product(offer.sku), settings.region(offer.region)
        if product is None:
            return decide([Condition("not_whitelisted", False, offer.sku)])
        if region is None or not region.enabled:
            return decide([Condition("region_disabled", False, offer.region)])
        if offer.currency != "GEL" and offer.currency not in ctx.fx_to_gel:
            return decide([Condition("fx_rate_missing", False, offer.currency)])
        landed = landed_cost_minor(offer, product, region, ctx)
        margin = margin_pct(landed, product)
        return decide(
            [
                Condition(
                    "landed_cost",
                    landed <= product.target_landed_cost_minor,
                    str(landed),
                    f"≤{product.target_landed_cost_minor}",
                ),
                Condition(
                    "margin", margin >= product.min_margin_pct, f"{margin}%", f"≥{product.min_margin_pct}%"
                ),
                Condition("stock", offer.stock >= product.moq, str(offer.stock), f"≥{product.moq}"),
            ]
        )

    def size(self, offer: Offer, settings: Settings, ctx: Context) -> Size:
        product, region = settings.product(offer.sku), settings.region(offer.region)
        if product is None or region is None:
            return Size(0, 0, "GEL", "not_whitelisted")
        landed = landed_cost_minor(offer, product, region, ctx)
        need = ctx.reorder_need if ctx.reorder_need is not None else product.max_qty
        qty = min(
            product.max_qty,
            product.max_qty_per_run,
            floor_div(product.max_budget_per_sku_minor, landed),
            need,
            offer.stock,
        )
        if qty < product.moq:
            return Size(0, 0, "GEL", "below_moq")
        return Size(qty, qty * landed, "GEL")

    def score(self, offers: list[Offer], settings: Settings, ctx: Context) -> list[Scored]:
        """Only offers that pass; the best margin first, ties by the region's priority (§4.5)."""
        passing = []
        for o in offers:
            if self.evaluate(o, settings, ctx).buy:
                product, region = settings.product(o.sku), settings.region(o.region)
                assert product is not None
                assert region is not None
                passing.append(
                    (margin_pct(landed_cost_minor(o, product, region, ctx), product), region.priority, o)
                )
        passing.sort(key=lambda t: (-t[0], t[1]))
        return [Scored(o, m) for m, _p, o in passing]

    def revalidate(self, original: Size, fresh: Offer, settings: Settings, ctx: Context) -> Recheck:
        return recheck(self, original, fresh, settings, ctx)


PROFILE = ImportLandedCost()
