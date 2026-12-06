"""Changing the bound card and binding a card through Flitt (ADR-0031).

- TBC card change: the active mandate is signed again with the same terms (no limit grows), and the new card
  is bound on the bank's page. The old card keeps paying until the new one is confirmed. Once it is
  confirmed, the old card's token is deleted at the bank, outside any DB transaction, and audited.
- Flitt card: Flitt's hosted checkout with `required_rectoken` holds a small amount. On return, the status is
  read from Flitt (never trusted from the redirect), the hold is released, and the token is stored encrypted
  on the mandate. Flitt has no call to delete a token, so a replaced token is simply forgotten.
"""

from __future__ import annotations

import logging
import secrets

from control_plane import db
from control_plane.audit import chain
from control_plane.context import AppContext
from control_plane.errors import AppError
from control_plane.mandates import service as mandates
from control_plane.models import Mandate
from control_plane.payments.base import CreatePayment, PaymentError

log = logging.getLogger("mandates.cards")
FLITT_BINDING_MINOR = 10  # 0.10 GEL, held and released at once (as for TBC)


# ── TBC: change the card ───────────────────────────────────────────────────────────────────────────
async def change_tbc_card(ctx: AppContext) -> str:
    """Sign the active mandate again with the same terms and return the bank page for the new card."""
    async with db.session_scope() as s:
        current = await mandates.require_active(s)
        terms = mandates.body_of(current).terms
        _m, url = await mandates.create_and_bind(ctx, s, terms)
        await chain.append(s, "human", "mandate.card_change_started", {"mandate_id": current.id})
    if not url:
        raise AppError(409, "card_change_unavailable", "this bank mode has no saved card to change")
    return url


async def forget_old_card(ctx: AppContext, old_pk: int | None, new_pk: int) -> None:
    """After a new card is active: delete the superseded version's token at the bank (no DB txn open)."""
    if old_pk is None or old_pk == new_pk:
        return
    async with db.session_scope() as s:
        old, new = await s.get(Mandate, old_pk), await s.get(Mandate, new_pk)
        if old is None or new is None or new.status != "active" or old.status != "superseded":
            return
        if not old.rec_id_enc:
            return
        token, card = ctx.decrypt(old.rec_id_enc), old.card_mask
    try:
        await ctx.payments.delete_card(token)
    except PaymentError as exc:  # kept encrypted; tried again on the next card change or revoke
        log.warning("old card %s not deleted at the bank yet: %s", card, exc)
        async with db.session_scope() as s:
            await chain.append(s, "bank", "mandate.old_card_delete_failed", {"card": card})
        return
    async with db.session_scope() as s:
        old = await s.get(Mandate, old_pk)
        if old is not None:
            old.rec_id_enc = None
        await chain.append(s, "bank", "mandate.old_card_deleted", {"card": card})


# ── Flitt: bind or change the Flitt card ───────────────────────────────────────────────────────────
async def start_flitt_binding(ctx: AppContext) -> str:
    if ctx.flitt is None:
        raise AppError(404, "flitt_unavailable", "the Flitt rail is not configured")
    async with db.session_scope() as s:
        m = await mandates.require_active(s)
        order = f"fbind{m.pk}{secrets.token_hex(6)}"
        m.flitt_binding_id = order
        await chain.append(s, "human", "mandate.flitt_binding_started", {"mandate_id": m.id, "order": order})
    req = CreatePayment(
        amount_minor=FLITT_BINDING_MINOR,
        merchant_payment_id=order,
        extra=m.id[:25],
        extra2=f"fbind:{m.version}",
        description="Card binding",
        language=ctx.settings.default_lang,
        pre_auth=True,
        save_card=True,
        return_url=f"{ctx.settings.public_base_url}/settings/payments?flitt=back",
    )
    try:
        created = await ctx.flitt.create_payment(req)
    except PaymentError as exc:
        raise AppError(502, "bank_unavailable", f"Flitt binding could not start: {exc}") from exc
    if not created.approval_url:
        raise AppError(502, "bank_no_approval_url", "Flitt did not return a checkout URL")
    return created.approval_url


async def finish_flitt_binding(ctx: AppContext) -> str:
    """bound | failed | pending | none. The status comes from Flitt itself; the redirect proves nothing."""
    if ctx.flitt is None:
        raise AppError(404, "flitt_unavailable", "the Flitt rail is not configured")
    async with db.session_scope() as s:
        m = await mandates.require_active(s)
        order, pk = m.flitt_binding_id, m.pk
    if not order:
        return "none"
    try:
        status = await ctx.flitt.get_status(order)
    except PaymentError as exc:
        log.info("Flitt binding %s not readable yet: %s", order, exc)
        return "pending"
    if status.status in ("Failed", "Expired"):
        await _close(ctx, pk, order, None, None, "mandate.flitt_binding_failed")
        return "failed"
    if status.status != "WaitingConfirm" or not status.rec_id:
        return "pending"
    try:
        await ctx.flitt.cancel(order, FLITT_BINDING_MINOR)  # release the 0.10 GEL hold at once
    except PaymentError as exc:  # the token is valid anyway; the small hold lapses at the bank
        log.warning("Flitt binding hold %s not released: %s", order, exc)
    await _close(ctx, pk, order, status.rec_id, status.card_mask, "mandate.flitt_card_bound")
    return "bound"


async def _close(
    ctx: AppContext, pk: int | None, order: str, token: str | None, mask: str | None, event: str
) -> None:
    async with db.session_scope() as s:
        m = await s.get(Mandate, pk)
        if m is None or m.flitt_binding_id != order:
            return  # another attempt took over
        m.flitt_binding_id = None
        card = f"•••• {mask[-4:]}" if mask else None
        if token:
            m.flitt_token_enc, m.flitt_card_mask = ctx.encrypt(token), card
        await chain.append(s, "bank", event, {"mandate_id": m.id, "order": order, "card": card})
