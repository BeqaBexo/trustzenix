"""Hold-to-Verify payment flow (spec §6.5, §10.5, §10.6).

Rules: never hold a DB transaction while waiting on the bank; an unknown state is never "paid";
after any callback/timeout the bank is asked (GET) before anything else happens.
"""

from __future__ import annotations

import asyncio
import logging
from datetime import timedelta
from typing import Any

from sqlmodel import col, select
from sqlmodel.ext.asyncio.session import AsyncSession

from control_plane import clock, db, tenancy
from control_plane.audit import chain
from control_plane.context import AppContext
from control_plane.errors import AppError, conflict, not_found
from control_plane.ids import new_id
from control_plane.mandates import service as mandates
from control_plane.merchants_client.client import MerchantToolError, MerchantUnavailable
from control_plane.models import Approval, Cart, Delivery, Mandate, Payment, PaymentToken, Refund, Run
from control_plane.money import fmt_gel, to_minor
from control_plane.payments import tokens
from control_plane.payments.base import (
    CreatePayment,
    ExecutePayment,
    PaymentError,
    PaymentRejected,
    PaymentStatus,
    PaymentUnknown,
)

log = logging.getLogger("payments")
OPEN_HOLD = ("WaitingConfirm",)
UNSETTLED = ("creating", "pending_bank", "Created", "Processing")


def merchant_payment_id(cart_hash: str) -> str:
    return cart_hash.removeprefix("sha256:")[:16]


def extra2_for(cart_hash: str) -> str:
    return "cart:" + merchant_payment_id(cart_hash)


async def _set_run(s: AsyncSession, run_id: str | None, status: str, reason: str | None = None) -> None:
    if run_id and (run := await s.get(Run, run_id)):
        run.status, run.updated_at = status, clock.now()
        if reason:
            run.blocked_reason = reason


async def pay_cart(
    ctx: AppContext, run_id: str, cart_id: str, *, token_id: str | None = None, scenario: str | None = None
) -> dict[str, Any]:
    """Issue (or reuse) a one-time token, consume it atomically, then ask the bank for a preAuth hold."""
    async with db.session_scope() as s:
        run, cart = await s.get(Run, run_id), await s.get(Cart, cart_id)
        if run is None or cart is None:
            raise not_found("run or cart")
        mandate = await mandates.require_active(s)
        if token_id is None:
            approved = (
                await s.exec(
                    select(Approval).where(Approval.cart_id == cart.id, Approval.status == "approved")
                )
            ).first()
            token_id = tokens.issue(
                s, cart, mandate.id, ctx.settings.payment_token_ttl_s, human_present=approved is not None
            ).id
            await s.flush()
        try:
            await tokens.consume(s, token_id, cart=cart)
        except tokens.TokenRejected:
            await chain.append(
                s,
                "policy",
                "security.blocked",
                {
                    "layer": "token",
                    "token": token_id[:14] + "…",
                    "reason": "token already used, revoked or expired",
                },
                run_id=run_id,
            )
            return {"blocked": True, "blocked_by": "token", "status": "replay_blocked"}
        rec_id = ctx.decrypt(mandate.rec_id_enc) if mandate.rec_id_enc else None
        on_solana = bool(cart.body_json.get("settlement"))
        if on_solana and ctx.solana is None:
            await _revoke_token(s, token_id)
            await _set_run(s, run_id, "payment_failed", "solana:rail_disabled")
            return {"blocked": False, "status": "payment_failed"}
        payment = Payment(
            id=new_id("pay"),
            run_id=run_id,
            token_id=token_id,
            cart_id=cart.id,
            mandate_id=mandate.id,
            provider="solana" if on_solana else ctx.payments.name,
            currency="USDC" if on_solana else "GEL",
            merchant_payment_id=merchant_payment_id(cart.cart_hash),
            status="creating",
            amount_minor=cart.total_minor,
        )
        s.add(payment)
        await _set_run(s, run_id, "paying")
        await chain.append(
            s,
            "system",
            "payment.token_used",
            {"token": token_id[:14] + "…", "amount": fmt_gel(cart.total_minor)},
            run_id=run_id,
        )
        payment_id, extra, mpid = payment.id, mandate.id[:25], payment.merchant_payment_id
        amount, extra2 = cart.total_minor, extra2_for(cart.cart_hash)
    if on_solana:
        return await _call_solana(ctx, payment_id, run_id)
    return await _call_bank(ctx, payment_id, run_id, rec_id, amount, mpid, extra, extra2, scenario)


async def _call_bank(
    ctx: AppContext,
    payment_id: str,
    run_id: str,
    rec_id: str | None,
    amount: int,
    mpid: str,
    extra: str,
    extra2: str,
    scenario: str | None,
) -> dict[str, Any]:
    try:
        if ctx.settings.tbc_agent_mode == "recurring" and rec_id:
            status = await ctx.payments.execute(
                ExecutePayment(
                    rec_id=rec_id, amount_minor=amount, merchant_payment_id=mpid, extra=extra, extra2=extra2
                ),
                scenario=scenario,
            )
        else:
            status = await ctx.payments.create_payment(
                CreatePayment(
                    amount_minor=amount,
                    merchant_payment_id=mpid,
                    extra=extra,
                    extra2=extra2,
                    description="TrustZenix purchase",
                    language=ctx.settings.default_lang,
                    return_url=f"{ctx.settings.public_base_url}/run/{run_id}",
                ),
                scenario=scenario,
            )
    except PaymentUnknown as exc:
        async with db.session_scope() as s:
            p = await s.get(Payment, payment_id)
            assert p is not None
            p.status, p.updated_at = "pending_bank", clock.now()
            await _set_run(s, run_id, "pending_bank")
            await chain.append(
                s, "bank", "payment.unknown", {"payment_id": payment_id, "error": str(exc)}, run_id=run_id
            )
        return {"blocked": False, "status": "pending_bank"}
    except PaymentRejected as exc:
        async with db.session_scope() as s:
            p = await s.get(Payment, payment_id)
            assert p is not None
            p.status, p.updated_at = "Failed", clock.now()
            await _revoke_token(s, p.token_id)
            await _set_run(s, run_id, "payment_failed", f"bank_rejected:{exc.result_code or exc.status}")
            await chain.append(
                s, "bank", "payment.rejected", {"payment_id": payment_id, "error": str(exc)}, run_id=run_id
            )
        return {"blocked": False, "status": "payment_failed"}
    return await settle(ctx, payment_id, status)


async def _call_solana(ctx: AppContext, payment_id: str, run_id: str) -> dict[str, Any]:
    """USDC hold into the escrow (ADR-0016); no DB transaction is open while the cluster is called."""
    result = await ctx.solana_provider().hold(payment_id)
    return await apply_rail(ctx, payment_id, run_id, result)


async def apply_rail(
    ctx: AppContext, payment_id: str, run_id: str | None, result: Any, captured_gel: int | None = None
) -> dict[str, Any]:
    """Translate a Solana RailResult into the same state changes a TPay status causes."""
    async with db.session_scope() as s:
        p = await s.get(Payment, payment_id)
        assert p is not None
        raw = dict(p.raw_last_json or {})
        if result.signature:
            raw.setdefault("signatures", {})[result.status] = result.signature
            p.pay_id = p.pay_id or result.signature
        if result.status == "pending_bank":
            p.status, p.raw_last_json, p.updated_at = "pending_bank", raw, clock.now()
            await _set_run(s, run_id, "pending_bank")
            await chain.append(
                s, "bank", "payment.unknown", {"payment_id": payment_id, "rail": "solana"}, run_id=run_id
            )
            return {"blocked": False, "status": "pending_bank"}
        if result.status == "Failed":
            p.status, p.raw_last_json, p.updated_at = "Failed", raw, clock.now()
            await _revoke_token(s, p.token_id)
            await _set_run(s, run_id, "payment_failed", f"solana:{result.reason}")
            await chain.append(
                s,
                "bank",
                "payment.rejected",
                {"payment_id": payment_id, "rail": "solana", "error": result.reason},
                run_id=run_id,
            )
            return {"blocked": False, "status": "payment_failed"}
        amount = p.amount_minor
        if result.status == "WaitingConfirm" and result.reason:  # settle failed: the money is still held
            await chain.append(
                s,
                "bank",
                "payment.settle_failed",
                {"payment_id": payment_id, "error": result.reason},
                run_id=run_id,
            )
            raise AppError(502, "solana_settle_failed", "the chain did not accept the settlement; still held")
    confirmed = captured_gel if captured_gel is not None else 0
    if result.status == "Returned":
        confirmed = 0
    returned = amount - confirmed if result.status in ("Returned", "PartialReturned") else 0
    status = PaymentStatus(
        pay_id=result.signature or "",
        status=result.status,
        amount_minor=amount,
        confirmed_minor=amount if result.status == "Succeeded" else confirmed,
        returned_minor=returned,
        raw=raw,
    )
    return await settle(ctx, payment_id, status)


async def _revoke_token(s: AsyncSession, token_id: str | None) -> None:
    if token_id and (t := await s.get(PaymentToken, token_id)) and t.revoked_at is None:
        t.revoked_at = clock.now()


async def settle(ctx: AppContext, payment_id: str, status: PaymentStatus) -> dict[str, Any]:
    """Apply a bank status (from the create call, a GET after a callback, or the reconciler)."""
    confirm: tuple[str, str] | None = None
    async with db.session_scope() as s:
        p = await s.get(Payment, payment_id)
        if p is None:
            raise not_found("payment")
        before = p.status
        p.pay_id = p.pay_id or status.pay_id
        p.status, p.raw_last_json, p.updated_at = status.status, status.raw, clock.now()
        p.confirmed_minor, p.returned_minor = status.confirmed_minor, status.returned_minor
        if before == status.status:
            await chain.append(
                s,
                "bank",
                "payment.status_unchanged",
                {"payment_id": p.id, "status": p.status},
                run_id=p.run_id,
            )
            return {"blocked": False, "status": p.status}
        await chain.append(
            s,
            "bank",
            "payment.status",
            {"payment_id": p.id, "pay_id": p.pay_id, "from": before, "to": status.status},
            run_id=p.run_id,
        )
        if status.status == "WaitingConfirm" and p.purpose == "purchase":
            seconds = ctx.settings.hold_max_seconds
            if p.provider == "solana":  # escrow holds auto-refund after the TTL (spec-solana §4.1)
                seconds = min(seconds, ctx.settings.solana_hold_ttl_min * 60)
            p.hold_deadline = clock.now() + timedelta(seconds=seconds)
            await _set_run(s, p.run_id, "paid_hold")
            cart = await s.get(Cart, p.cart_id) if p.cart_id else None
            if cart and p.order_id is None:
                confirm = (cart.merchant_id, cart.quote_id)
        elif status.status in ("Failed", "Expired"):
            await _revoke_token(s, p.token_id)
            await _set_run(s, p.run_id, "payment_failed", f"bank_{status.status.lower()}")
            if ctx.notifier:
                await ctx.notifier.notify(
                    s, "payment_failed", f"TrustZenix: bank declined {fmt_gel(p.amount_minor)}"
                )
        elif status.status == "Succeeded" and p.purpose == "purchase":
            await _set_run(s, p.run_id, "completed")
    if confirm:
        await _confirm_order(ctx, payment_id, *confirm)
    return {"blocked": False, "status": status.status}


async def _confirm_order(ctx: AppContext, payment_id: str, merchant_id: str, quote_id: str) -> None:
    """Order is placed only after the money is held. If the shop cannot accept it, release the hold (E8)."""
    try:
        order = await ctx.merchants.call(
            merchant_id, "confirm_order", {"quote_id": quote_id, "payment_ref": payment_id}
        )
    except (MerchantToolError, MerchantUnavailable) as exc:
        async with db.session_scope() as s:
            p = await s.get(Payment, payment_id)
            assert p is not None
            await chain.append(
                s,
                "merchant",
                "order.rejected",
                {"payment_id": payment_id, "error": str(exc)[:200]},
                run_id=p.run_id,
            )
            _pay_id, run_id = p.pay_id, p.run_id
        await cancel_hold(ctx, payment_id, reason="merchant_rejected")
        async with db.session_scope() as s:
            await _set_run(s, run_id, "cancelled", "merchant_rejected")
        return
    async with db.session_scope() as s:
        p = await s.get(Payment, payment_id)
        assert p is not None
        p.order_id = order["order_id"]
        await chain.append(
            s,
            "merchant",
            "order.confirmed",
            {"payment_id": payment_id, "order_id": p.order_id},
            run_id=p.run_id,
        )


async def cancel_hold(ctx: AppContext, payment_id: str, *, reason: str) -> None:
    async with db.session_scope() as s:
        p = await s.get(Payment, payment_id)
        if p is None or p.status not in OPEN_HOLD or not p.pay_id:
            return
        pay_id, on_solana = p.pay_id, p.provider == "solana"
    if on_solana:
        try:
            await apply_rail(ctx, payment_id, None, await ctx.solana_provider().settle(payment_id, 0))
        except AppError as exc:
            log.warning("escrow release of %s failed: %s", payment_id, exc)
            return
        async with db.session_scope() as s:
            p = await s.get(Payment, payment_id)
            await chain.append(
                s,
                "system",
                "payment.hold_released",
                {"payment_id": payment_id, "reason": reason, "rail": "solana"},
                run_id=p.run_id if p else None,
            )
        return
    try:
        await ctx.payments.cancel(pay_id, None)
        status = await ctx.payments.get_status(pay_id)
    except PaymentError as exc:
        log.warning("cancel of %s failed: %s", pay_id, exc)
        return
    await settle(ctx, payment_id, status)
    async with db.session_scope() as s:
        p = await s.get(Payment, payment_id)
        await chain.append(
            s,
            "system",
            "payment.hold_released",
            {"payment_id": payment_id, "reason": reason},
            run_id=p.run_id if p else None,
        )


async def _callback_tenant(pay_id: str, status: PaymentStatus) -> str | None:
    """The bank names a payment, not a company: find whose it is (ADR-0020 §1)."""
    tenant_id = await db.resolve_tenant("payment", pay_id) or await db.resolve_tenant(
        "mandate_binding", pay_id
    )
    if tenant_id is None and status.extra2 and status.extra2.startswith("cart:"):
        tenant_id = await db.resolve_tenant("payment", status.extra2[5:])
    return tenant_id


async def handle_callback(ctx: AppContext, pay_id: str) -> None:
    """TBC callback carries only PaymentId: re-read the status with GET (single source of truth)."""
    status = await ctx.payments.get_status(pay_id)
    with tenancy.use(await _callback_tenant(pay_id, status)):  # unknown → platform scope, audited there
        await _handle_callback(ctx, pay_id, status)


async def _handle_callback(ctx: AppContext, pay_id: str, status: PaymentStatus) -> None:
    async with db.session_scope() as s:
        p = (await s.exec(select(Payment).where(Payment.pay_id == pay_id))).first()
        if (
            p is None and status.extra2 and status.extra2.startswith("cart:")
        ):  # payment created during a timeout
            p = (
                await s.exec(
                    select(Payment).where(
                        Payment.merchant_payment_id == status.extra2[5:], col(Payment.status).in_(UNSETTLED)
                    )
                )
            ).first()
        if p is None:
            m = (await s.exec(select(Mandate).where(Mandate.binding_pay_id == pay_id))).first()
            if m:
                await mandates.finalize_binding(ctx, s, m)
            else:
                await chain.append(s, "bank", "callback.unknown_payment", {"pay_id": pay_id})
            return
        payment_id = p.id
    await settle(ctx, payment_id, status)


async def confirm_delivery(
    ctx: AppContext, payment_id: str, delivered: list[dict[str, Any]], evidence: str | None
) -> dict[str, Any]:
    """Capture only what arrived (Hold-to-Verify). completion ≤ held; TBC releases the rest automatically."""
    async with db.session_scope() as s:
        p = await s.get(Payment, payment_id)
        if p is None or p.cart_id is None:
            raise not_found("payment")
        if p.status != "WaitingConfirm" or not p.pay_id:
            raise conflict("payment_not_held", f"payment is {p.status}")
        cart = await s.get(Cart, p.cart_id)
        assert cart is not None
        got = {d["sku"]: int(d["qty"]) for d in delivered}
        expected = [
            {"sku": ln["sku"], "qty": ln["qty"], "unit_price": ln["unit_price"]}
            for ln in cart.body_json["lines"]
        ]
        captured = sum(
            to_minor(ln["unit_price"]) * min(max(got.get(ln["sku"], 0), 0), ln["qty"]) for ln in expected
        )
        captured = min(captured, p.amount_minor)
        verdict = "full" if captured == p.amount_minor else ("none" if captured == 0 else "partial")
        s.add(
            Delivery(
                payment_id=p.id,
                expected_json=expected,
                delivered_json=delivered,
                evidence_ref=evidence,
                verdict=verdict,
                captured_minor=captured,
            )
        )
        await chain.append(
            s,
            "human",
            "delivery.confirmed",
            {"payment_id": p.id, "verdict": verdict, "captured": fmt_gel(captured)},
            run_id=p.run_id,
        )
        pay_id, run_id = p.pay_id, p.run_id
        on_solana, held_gel = p.provider == "solana", p.amount_minor
        delivered_base = _delivered_usdc(cart, got) if on_solana else 0
        if verdict == "partial" and ctx.notifier:
            await ctx.notifier.notify(
                s, "delivery_partial", f"TrustZenix: partial delivery, captured {fmt_gel(captured)}"
            )
    if on_solana:
        result = await ctx.solana_provider().settle(payment_id, delivered_base)
        out = await apply_rail(ctx, payment_id, run_id, result, captured_gel=captured)
        if captured == 0:
            async with db.session_scope() as s:
                await _set_run(s, run_id, "cancelled", "not_delivered")
        return {
            "verdict": verdict,
            "captured_minor": captured,
            "returned_minor": held_gel - captured,
            "status": out["status"],
            "usdc_delivered_base": delivered_base,
        }
    try:
        if captured == 0:
            await ctx.payments.cancel(pay_id, None)
        else:
            await ctx.payments.complete(pay_id, captured)
        status = await ctx.payments.get_status(pay_id)
    except PaymentError as exc:
        raise AppError(502, "bank_unavailable", str(exc)) from exc
    await settle(ctx, payment_id, status)
    if captured == 0:
        async with db.session_scope() as s:
            await _set_run(s, run_id, "cancelled", "not_delivered")
    return {
        "verdict": verdict,
        "captured_minor": captured,
        "returned_minor": status.returned_minor,
        "status": status.status,
    }


def _delivered_usdc(cart: Cart, got: dict[str, int]) -> int:
    """USDC to pay the merchant: the signed unit prices × what arrived (never more than ordered)."""
    from control_plane.rails.solana.amounts import to_base_units

    prices = cart.body_json["settlement"]["unit_prices"]
    held = to_base_units(cart.body_json["settlement"]["amount"])
    total = sum(
        to_base_units(prices[ln["sku"]]) * min(max(got.get(ln["sku"], 0), 0), int(ln["qty"]))
        for ln in cart.body_json["lines"]
    )
    return min(total, held)


async def refund(ctx: AppContext, payment_id: str, amount_minor: int, reason: str) -> Refund:
    async with db.session_scope() as s:
        p = await s.get(Payment, payment_id)
        if p is None:
            raise not_found("payment")
        if p.provider == "solana":  # the custodial escrow has already paid the merchant (ADR-0016 §7)
            raise conflict(
                "solana_refund_after_settle", "a settled Solana payment is refunded by the merchant"
            )
        if p.status not in ("Succeeded", "PartialReturned") or not p.pay_id:
            raise conflict("payment_not_captured", f"payment is {p.status}")
        refundable = p.amount_minor - p.returned_minor
        if not 0 < amount_minor <= refundable:
            raise AppError(
                422, "refund_amount_invalid", f"refund must be between 0.01 and {fmt_gel(refundable)}"
            )
        pay_id = p.pay_id
    try:
        await ctx.payments.cancel(pay_id, amount_minor)
        status = await ctx.payments.get_status(pay_id)
    except PaymentRejected as exc:
        raise AppError(409, "bank_refused_refund", exc.detail) from exc
    except PaymentError as exc:
        raise AppError(502, "bank_unavailable", str(exc)) from exc
    await settle(ctx, payment_id, status)
    async with db.session_scope() as s:
        from control_plane.audit.receipt import dispute_pack

        p = await s.get(Payment, payment_id)
        assert p is not None
        pack = await dispute_pack(s, p, amount_minor, reason)
        r = Refund(
            id=new_id("rfd"),
            payment_id=payment_id,
            amount_minor=amount_minor,
            reason=reason,
            status="completed",
            dispute_pack_json=pack,
        )
        s.add(r)
        await chain.append(
            s,
            "human",
            "payment.refunded",
            {"payment_id": payment_id, "amount": fmt_gel(amount_minor), "reason": reason},
            run_id=p.run_id,
        )
        return r


async def revoke_everything(
    ctx: AppContext, s: AsyncSession, *, actor: str, reason: str, delete_card_of: Mandate | None
) -> dict[str, int]:
    """Kill switch / revocation: revoke tokens, cancel holds, reject approvals, delete the saved card."""
    revoked = await tokens.revoke_open(s)
    approvals = (await s.exec(select(Approval).where(Approval.status == "pending"))).all()
    for a in approvals:
        a.status, a.reason, a.decided_at = "rejected", reason, clock.now()
    runs = (
        await s.exec(
            select(Run).where(
                col(Run.status).in_(("running", "awaiting_owner", "awaiting_approval", "paying"))
            )
        )
    ).all()
    for run in runs:
        run.status, run.blocked_reason = "cancelled", reason
    holds = (await s.exec(select(Payment).where(col(Payment.status).in_(OPEN_HOLD)))).all()
    cancelled = 0
    for p in holds:
        if p.provider == "solana":  # escrow release runs after this transaction commits (no tx held open)
            task = asyncio.create_task(cancel_hold(ctx, p.id, reason=reason))
            ctx.background.add(task)
            task.add_done_callback(ctx.background.discard)
            cancelled += 1
        elif p.pay_id:
            try:
                await ctx.payments.cancel(p.pay_id, None)
                p.status, p.returned_minor = "Returned", p.amount_minor
                cancelled += 1
            except PaymentError as exc:
                log.error("kill switch could not cancel %s: %s", p.pay_id, exc)
        if p.run_id and (run := await s.get(Run, p.run_id)):
            run.status, run.blocked_reason = "cancelled", reason
    card_deleted = 0
    if delete_card_of and delete_card_of.rec_id_enc:
        try:
            await ctx.payments.delete_card(ctx.decrypt(delete_card_of.rec_id_enc))
            delete_card_of.rec_id_enc, card_deleted = None, 1
        except PaymentError as exc:
            log.error("saved card delete failed: %s", exc)
    stats = {
        "tokens_revoked": revoked,
        "holds_cancelled": cancelled,
        "approvals_rejected": len(approvals),
        "runs_cancelled": len(runs),
        "cards_deleted": card_deleted,
    }
    await chain.append(
        s,
        actor if actor in ("human", "system") else "system",
        "kill_switch.effects",
        stats | {"reason": reason},
    )
    return stats
