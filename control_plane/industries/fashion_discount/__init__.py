"""FASHION_DISCOUNT (spec v2.1 §4.4): branded apparel and shoes on discount, with a deterministic quantity."""

from __future__ import annotations

from decimal import Decimal
from typing import Annotated, Literal

from pydantic import Field, model_validator

from control_plane.industries.contract import (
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
)

Category = Literal["shoes", "apparel", "accessories", "outerwear"]
Pct = Annotated[Decimal, Field(ge=0, le=90)]


class Settings(Strict):
    industry_24h_limit_minor: int = Field(gt=0)
    allowed_brands: list[str] = Field(min_length=1)
    allowed_categories: list[Category] = Field(min_length=1)
    min_discount_pct: Pct | None = Decimal(25)
    max_unit_price_minor: int | None = Field(default=None, gt=0)
    deep_discount_pct: Pct
    allowed_sizes: list[str] = Field(min_length=1)
    default_qty: int = Field(ge=1)
    max_qty_per_sku: int = Field(ge=1)
    max_qty_per_order: int = Field(ge=1)
    max_qty_per_sku_24h: int = Field(ge=1)
    max_order_amount_minor: int = Field(gt=0)
    recheck_price_before_pay: bool = True

    @model_validator(mode="after")
    def _consistent(self) -> Settings:  # §4.8: contradictions are refused on save
        if self.min_discount_pct is None and self.max_unit_price_minor is None:
            raise ValueError("price_rule_missing")
        if self.min_discount_pct is not None and self.deep_discount_pct < self.min_discount_pct:
            raise ValueError("deep_discount_below_min")
        if self.default_qty > self.max_qty_per_sku:
            raise ValueError("default_qty_above_max_per_sku")
        if self.max_qty_per_order < self.max_qty_per_sku or self.max_qty_per_sku_24h < self.max_qty_per_sku:
            raise ValueError("qty_caps_below_max_per_sku")
        if self.max_order_amount_minor > self.industry_24h_limit_minor:
            raise ValueError("order_amount_above_industry_limit")
        if _size_systems(self.allowed_sizes) != 1:
            raise ValueError("mixed_size_systems")
        return self


class Offer(Strict):
    sku: str
    brand: str
    category: Category
    size: str
    price_minor: int = Field(gt=0)
    reference_price_minor: int = Field(gt=0)
    stock: int = Field(ge=0)
    is_new: bool
    original: bool
    defect: bool


def _size_systems(sizes: list[str]) -> int:
    return len({"numeric" if s.isdigit() else "letters" for s in sizes})


def discount_pct(o: Offer) -> Decimal:
    return pct(o.reference_price_minor - o.price_minor, o.reference_price_minor)


class FashionDiscount:
    code = "FASHION_DISCOUNT"
    lifecycle = Lifecycle.INSTANT_PAY
    settings_schema = Settings
    offer_schema = Offer

    def evaluate(self, offer: Offer, settings: Settings, ctx: Context) -> Decision:
        d = discount_pct(offer)
        by_discount = settings.min_discount_pct is not None and d >= settings.min_discount_pct
        by_price = (
            settings.max_unit_price_minor is not None and offer.price_minor <= settings.max_unit_price_minor
        )
        return decide(
            [
                Condition("price", by_discount or by_price, f"{d}%", f"≥{settings.min_discount_pct}%"),
                Condition("brand", offer.brand in settings.allowed_brands, offer.brand),
                Condition("category", offer.category in settings.allowed_categories, offer.category),
                Condition("size", offer.size in settings.allowed_sizes, offer.size),
                Condition("condition", offer.is_new and offer.original and not offer.defect),
                Condition("stock", offer.stock >= 1, str(offer.stock), "≥1"),
            ]
        )

    def size(self, offer: Offer, settings: Settings, ctx: Context) -> Size:
        wanted = (
            settings.max_qty_per_sku
            if discount_pct(offer) >= settings.deep_discount_pct
            else settings.default_qty
        )
        qty = min(
            wanted,
            offer.stock,
            settings.max_qty_per_order,
            settings.max_qty_per_sku_24h - ctx.bought_sku_24h,
            floor_div(settings.max_order_amount_minor, offer.price_minor),
        )
        if qty <= 0:
            return Size(0, 0, "GEL", "qty_zero")
        return Size(qty, qty * offer.price_minor, "GEL")

    def score(self, offers: list[Offer], settings: Settings, ctx: Context) -> list[Scored]:
        """Deepest discount first, then the lower price (Decision Binding ranks the same way)."""
        ranked = sorted(offers, key=lambda o: (-discount_pct(o), o.price_minor, o.sku))
        return [Scored(o, discount_pct(o)) for o in ranked]

    def revalidate(self, original: Size, fresh: Offer, settings: Settings, ctx: Context) -> Recheck:
        return recheck(self, original, fresh, settings, ctx)


PROFILE = FashionDiscount()
