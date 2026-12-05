"""Merchants registry and CSV → MCP import (spec §8 `POST /merchants/import`, US-13, ADR-0013)."""

from __future__ import annotations

from fastapi import APIRouter, Request

from control_plane import db
from control_plane.api.schemas import MerchantImportIn
from control_plane.context import get_context
from control_plane.mandates import service as mandates
from control_plane.merchant_import import service as hosted
from control_plane.ratelimit import limiter
from control_plane.security import Operator

router = APIRouter(prefix="/merchants", tags=["merchants"], dependencies=[Operator])


@router.get("")
async def merchants() -> dict:
    ctx = get_context()
    async with db.session_scope() as s:
        mandate = await mandates.active(s)
        allowed = mandates.body_of(mandate).terms.allowed_merchants if mandate else []
        return {
            "merchants": await hosted.listing(ctx, s, allowed),
            "entitlement": await hosted.entitlement(s),
        }


@router.post("/import")
@limiter.limit("20/minute")
async def import_csv(request: Request, body: MerchantImportIn) -> dict:
    """dry_run (default) = validate + scan + preview, stores nothing; otherwise import all-or-nothing."""
    ctx = get_context()
    async with db.session_scope() as s:
        if body.dry_run:
            return await hosted.preview(s, body.csv, body.name_en, body.payee)
        return await hosted.import_catalog(ctx, s, body.csv, body.name_ka, body.name_en, body.payee)
