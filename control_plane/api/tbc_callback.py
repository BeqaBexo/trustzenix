"""TBC callback (spec §2.2, E4, E5): IP allowlist, carries only PaymentId, status always re-read via GET."""

from __future__ import annotations

import logging

from fastapi import APIRouter, Request

from control_plane import db
from control_plane.api.schemas import Callback
from control_plane.audit import chain
from control_plane.context import get_context
from control_plane.errors import AppError
from control_plane.payments import service as payments
from control_plane.payments.base import PaymentError
from control_plane.security import callback_allowlist, ip_allowed

log = logging.getLogger("callback")
router = APIRouter(tags=["tbc"])


@router.post("/tbc/callback")
async def callback(request: Request, body: Callback) -> dict:
    ctx = get_context()
    ip = request.client.host if request.client else None
    if not ip_allowed(ip, callback_allowlist(ctx.settings)):
        async with db.session_scope() as s:
            await chain.append(s, "system", "callback_rejected", {"ip": ip, "pay_id": body.PaymentId[:40]})
        raise AppError(403, "callback_forbidden", "callback source is not allowed")
    try:
        await payments.handle_callback(ctx, body.PaymentId)
    except PaymentError as exc:  # the reconciler will retry with GET
        log.warning("callback %s: bank status unavailable: %s", body.PaymentId, exc)
    return {"ok": True}
