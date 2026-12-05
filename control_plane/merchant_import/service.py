"""Hosted CSV merchants (ADR-0013): preview, import, and (re)registration in the MCP gateway.

The merchant runs the same `build_server()` as the container merchants. It is known after import, but the
agent may buy from it only once the owner signs a mandate that lists it.
"""

from __future__ import annotations

import re
import unicodedata
from typing import Any

from sqlmodel import col, func, select
from sqlmodel.ext.asyncio.session import AsyncSession

from control_plane import db, jobs, tenancy
from control_plane.audit import chain
from control_plane.context import AppContext
from control_plane.errors import AppError
from control_plane.mandates.signer import public_key_b64
from control_plane.merchant_import.csv_catalog import Catalog, parse
from control_plane.models import Merchant, MerchantCatalog, Plan, Tenant
from merchants.common.server import build_server, state_from_rows

HOSTED = "hosted:"


def merchant_id_for(name_en: str) -> str:
    ascii_name = unicodedata.normalize("NFKD", name_en).encode("ascii", "ignore").decode().lower()
    slug = re.sub(r"[^a-z0-9]+", "_", ascii_name).strip("_")[:24] or "shop"
    return f"merchant_{slug}"


async def entitlement(s: AsyncSession) -> dict[str, Any]:
    """Plan data decides: may this tenant import, and how many merchants may it have?"""
    tenant = await s.get(Tenant, tenancy.require())
    plan = await s.get(Plan, tenant.plan_id) if tenant else None
    limits = plan.limits_json if plan else {}
    count = (await s.exec(select(func.count()).select_from(Merchant).where(Merchant.active == True))).one()  # noqa: E712
    limit = limits.get("merchants")
    return {
        "csv_import": bool(limits.get("csv_import")),
        "limit": limit,
        "count": count,
        "room": limit is None or count < limit,
    }


def _summary(merchant_id: str, catalog: Catalog) -> dict[str, Any]:
    return {
        "ok": catalog.ok,
        "merchant_id": merchant_id,
        "products": len(catalog.rows),
        "categories": catalog.categories,
        "errors": [e.as_dict() for e in catalog.errors[:50]],
        "warnings": catalog.warnings[:50],
        "sha256": catalog.sha256,
        "currency": catalog.currency,
        "sample": [
            {k: r.get(k) for k in ("sku", "title_ka", "title_en", "category", "stock")}
            | {"price": r.get("price_gel") or r.get("price_usd")}
            for r in catalog.rows[:5]
        ],
    }


async def _check_target(s: AsyncSession, merchant_id: str, payee: str, currency: str) -> Merchant | None:
    existing = await s.get(Merchant, merchant_id)
    if existing is None:
        rights = await entitlement(s)
        if not rights["csv_import"]:
            raise AppError(403, "plan_no_csv_import", "your plan does not include CSV import")
        if not rights["room"]:
            raise AppError(403, "plan_merchant_limit", "your plan's merchant limit is reached")
        return None
    if not existing.url.startswith(HOSTED):
        raise AppError(409, "merchant_id_taken", "a merchant with this name already runs its own server")
    if existing.payee != payee:
        raise AppError(409, "payee_change_needs_new_merchant", "a new payee needs a new merchant (§9.2)")
    if existing.currency != currency:
        raise AppError(409, "currency_change_needs_new_merchant", "a new currency needs a new merchant")
    return existing


async def preview(s: AsyncSession, csv_text: str, name_en: str, payee: str) -> dict[str, Any]:
    merchant_id = merchant_id_for(name_en)
    catalog = parse(csv_text)
    await _check_target(s, merchant_id, payee, catalog.currency)
    return _summary(merchant_id, catalog)


async def import_catalog(
    ctx: AppContext, s: AsyncSession, csv_text: str, name_ka: str, name_en: str, payee: str
) -> dict[str, Any]:
    merchant_id = merchant_id_for(name_en)
    catalog = parse(csv_text)
    existing = await _check_target(s, merchant_id, payee, catalog.currency)
    if not catalog.ok:
        raise AppError(422, "csv_invalid", "the price list has errors", **_summary(merchant_id, catalog))
    if existing is None:
        key = ctx.keys.generate(merchant_id)  # custodial key: TrustZenix hosts this merchant
        s.add(
            Merchant(
                id=merchant_id,
                name_ka=name_ka,
                name_en=name_en,
                url=f"{HOSTED}{merchant_id}",
                public_key_b64=public_key_b64(key),
                payee=payee,
                trust=ctx.settings.imported_merchant_trust,
                currency=catalog.currency,
            )
        )
        await s.flush()
    else:
        existing.name_ka, existing.name_en, existing.active = name_ka, name_en, True
    stored = await s.get(MerchantCatalog, merchant_id)
    version = stored.version + 1 if stored else 1
    if stored is None:
        stored = MerchantCatalog(merchant_id=merchant_id, csv_sha256=catalog.sha256, rows_json=catalog.rows)
        s.add(stored)
    stored.version, stored.csv_sha256, stored.rows_json = version, catalog.sha256, catalog.rows
    await chain.append(
        s,
        "human",
        "merchant.imported",
        {
            "merchant_id": merchant_id,
            "version": version,
            "csv_sha256": catalog.sha256,
            "products": len(catalog.rows),
            "warnings": len(catalog.warnings),
        },
    )
    _register(ctx, merchant_id, name_ka, name_en, payee, catalog.rows, catalog.currency)
    return _summary(merchant_id, catalog) | {"version": version, "hosted": True}


def _register(
    ctx: AppContext,
    merchant_id: str,
    name_ka: str,
    name_en: str,
    payee: str,
    rows: list[dict[str, Any]],
    currency: str = "GEL",
) -> None:
    meta = {"id": merchant_id, "name_ka": name_ka, "name_en": name_en, "payee": payee, "currency": currency}
    state = state_from_rows(meta, rows, ctx.settings.demo_mode)
    ctx.merchants.register(merchant_id, build_server(state, ctx.keys.load(merchant_id)))
    ctx.hosted_merchants.add(merchant_id)


async def load_hosted(ctx: AppContext) -> int:
    """Startup and demo reset: the gateway mirrors the database (dropped merchants are unregistered)."""

    async def company_rows() -> list[tuple[Merchant, MerchantCatalog]]:
        async with db.session_scope() as s:
            return list(
                (
                    await s.exec(
                        select(Merchant, MerchantCatalog)
                        .join(MerchantCatalog, col(MerchantCatalog.merchant_id) == col(Merchant.id))
                        .where(Merchant.active == True)  # noqa: E712
                    )
                ).all()
            )

    rows = [row for found in (await jobs.each_tenant(company_rows, "load_hosted")).values() for row in found]
    current = set()
    for merchant, catalog in rows:
        if ctx.keys.exists(merchant.id):
            _register(
                ctx,
                merchant.id,
                merchant.name_ka,
                merchant.name_en,
                merchant.payee,
                catalog.rows_json,
                merchant.currency,
            )
            current.add(merchant.id)
    for gone in ctx.hosted_merchants - current:
        ctx.merchants.unregister(gone)
    ctx.hosted_merchants.intersection_update(current)
    return len(current)


async def listing(ctx: AppContext, s: AsyncSession, allowed: list[str]) -> list[dict[str, Any]]:
    catalogs = {c.merchant_id: c for c in (await s.exec(select(MerchantCatalog))).all()}
    merchants = (await s.exec(select(Merchant).order_by(col(Merchant.created_at)))).all()
    out = []
    for m in merchants:
        catalog = catalogs.get(m.id)
        out.append(
            {
                "id": m.id,
                "name_ka": m.name_ka,
                "name_en": m.name_en,
                "trust": m.trust,
                "active": m.active,
                "currency": m.currency,
                "hosted": m.url.startswith(HOSTED),
                "version": catalog.version if catalog else None,
                "products": len(catalog.rows_json) if catalog else None,
                "categories": sorted({r["category"] for r in catalog.rows_json}) if catalog else None,
                "imported_at": catalog.imported_at if catalog else None,
                "allowed": m.id in allowed,
                "online": m.id in ctx.merchants.known(),
            }
        )
    return out
