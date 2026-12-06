"""Guard Service (ADR-0024; user spec "TrustZenixLimitPay"): the only way money leaves for a journal purchase.

The agent and the person only *ask*; this module checks the offer again, applies the limits (pure Limit
Engine on the append-only ledger) under a per-company lock, sets 0 / 110 / 120 / 313 and pays.
A database transaction is never open while the bank or the FX source is
called; an unknown bank state is never "paid".
"""

from __future__ import annotations

import logging
import uuid
from datetime import timedelta
from decimal import Decimal
from typing import Any
from zoneinfo import ZoneInfo

from sqlalchemy import text
from sqlmodel import col, select
from sqlmodel.ext.asyncio.session import AsyncSession

from control_plane import clock, db, halt, tenancy
from control_plane.audit import chain
from control_plane.context import AppContext
from control_plane.fx import rates as fx
from control_plane.guard import journal_link, limits_data, notices, offers, rails
from control_plane.guard.domain.limits import Outcome, check_limits
from control_plane.guard.domain.status import Event, Status, transition
from control_plane.guard.models import LedgerEntry, PaymentTransaction, TransactionLog
from control_plane.journal import agent_settings
from control_plane.journal.models import Candidate, Request
from control_plane.mandates import service as mandates
from control_plane.models import PlatformSetting, Tenant
from control_plane.payments.base import (
    HELD,
    ExecutePayment,
    PaymentError,
    PaymentRejected,
    PaymentStatus,
    PaymentUnknown,
)
from control_plane.sources import service as sources

log = logging.getLogger("guard")
PAYING = -1  # internal: the limits allow it and the bank is (about to be) asked
BUYABLE = ("NEW", "SELECTED")
BANK_PAID, BANK_REFUSED = frozenset({"Succeeded"}), frozenset({"Failed", "Expired"})
_EVENT = {
    Outcome.WITHIN_LIMITS: Event.WITHIN_LIMITS,
    Outcome.APPROVAL: Event.INDUSTRY_LIMIT_EXCEEDED,
    Outcome.WAIT: Event.GLOBAL_LIMIT_EXCEEDED,
    Outcome.DENY: Event.LIMIT_DENIED,
}
_CHAIN_ACTOR = {"user": "human", "agent": "agent", "system": "system", "bank": "bank"}


class GuardError(Exception):
    def __init__(self, status: int, code: str, detail: str) -> None:
        super().__init__(detail)
        self.status, self.code, self.detail = status, code, detail


# ── reading data ───────────────────────────────────────────────────────────────────────────────────
async def setting(s: AsyncSession, key: str, default: int) -> int:
    row = await s.get(PlatformSetting, key)
    try:
        return int(row.value) if row and row.value.strip() else default
    except ValueError:
        return default


async def _tenant(s: AsyncSession) -> Tenant:
    tenant = await s.get(Tenant, tenancy.require())
    if tenant is None:
        raise GuardError(404, "not_found", "company not found")
    return tenant


async def card(ctx: AppContext, s: AsyncSession, tenant: Tenant) -> str | None:
    """The saved card to charge: the company's active mandate card; a demo company on mock payments uses the
    mock's built-in test card (ADR-0024 §2). None = no way to pay."""
    mandate = await mandates.active(s)
    if mandate is not None and mandate.rec_id_enc:
        return ctx.decrypt(mandate.rec_id_enc)
    if tenant.is_demo and ctx.settings.payment_provider == "mock":
        row = await s.get(PlatformSetting, "payments.test_rec_id")
        return row.value.strip() if row and row.value.strip() else None
    return None


async def _lock(s: AsyncSession) -> None:
    """One company's limit checks run one at a time (user spec §5.3, agent lock)."""
    await s.execute(text("SELECT pg_advisory_xact_lock(hashtext(:k))"), {"k": "guard:" + tenancy.require()})


async def _by_key(s: AsyncSession, key: str) -> PaymentTransaction | None:
    return (await s.exec(select(PaymentTransaction).where(PaymentTransaction.idempotency_key == key))).first()


# ── recording ──────────────────────────────────────────────────────────────────────────────────────
async def _log(
    s: AsyncSession, tx: PaymentTransaction, before: int | None, event: str, actor: str, actor_id: str | None
) -> None:
    """The transaction's own status log and the company's audit chain, in the caller's transaction."""
    data = {"amount_minor": tx.amount_minor, "reason": tx.reason, "checks": tx.checks_json}
    s.add(
        TransactionLog(
            tenant_id=tx.tenant_id,
            transaction_id=tx.id,
            from_status=before,
            to_status=tx.status,
            event=event,
            actor_type=actor,
            actor_id=actor_id,
            data_json=data,
        )
    )
    who = {"by": actor_id} if actor_id else {}
    await chain.append(
        s,
        _CHAIN_ACTOR.get(actor, "system"),
        f"guard.{event}",
        {"tx": tx.id, "status": tx.status, "amount_minor": tx.amount_minor, "reason": tx.reason} | who,
    )


def _ledger(s: AsyncSession, tx: PaymentTransaction, kind: str) -> None:
    s.add(
        LedgerEntry(
            tenant_id=tx.tenant_id,
            transaction_id=tx.id,
            kind=kind,
            amount_minor=tx.amount_minor,
            qty=tx.qty,
            tags_json=limits_data.tags(tx),
        )
    )


async def _set(
    s: AsyncSession, tx: PaymentTransaction, status: int, event: str, actor: str, actor_id: str | None
) -> None:
    before = tx.status
    tx.status, tx.updated_at = status, clock.now()
    await _log(s, tx, before, event, actor, actor_id)


async def _cancel(
    s: AsyncSession, tx: PaymentTransaction, reason: str, actor: str, actor_id: str | None, *, held: bool
) -> None:
    """313: final. A held reservation is let go in the same transaction."""
    if held:
        _ledger(s, tx, "RELEASE")
    tx.reason, tx.expires_at, tx.next_check_at = reason, None, None
    await _set(s, tx, 313, "cancelled", actor, actor_id)
    await journal_link.outcome(s, tx, actor, actor_id)
    await notices.cancelled(s, tx)


async def _paid(s: AsyncSession, tx: PaymentTransaction, bank: PaymentStatus) -> None:
    _ledger(s, tx, "SETTLE")
    tx.settled_at, tx.bank_pay_id, tx.bank_status = clock.now(), bank.pay_id, bank.status
    await _set(s, tx, 0, "paid", "bank", None)
    await journal_link.outcome(s, tx, "system", None)
    await notices.paid(s, tx)
    await notices.budget(s, tx)


# ── deciding ───────────────────────────────────────────────────────────────────────────────────────
async def _decide(
    s: AsyncSession, tenant: Tenant, tx: PaymentTransaction, req: Request, *, exclude: str | None = None
) -> Outcome:
    now = clock.now()
    rules = await limits_data.rules(s, tenant, tx, req)
    ledger = await limits_data.ledger(s, now, exclude)
    decision = check_limits(rules, ledger, limits_data.candidate(tx), now, ZoneInfo(tenant.timezone))
    tx.checks_json = limits_data.explain(decision)
    return decision.outcome


async def _apply(
    s: AsyncSession,
    tx: PaymentTransaction,
    outcome: Outcome,
    from_status: Status,
    actor: str,
    actor_id: str | None,
) -> None:
    """Set the status the limits ask for (validated by the status machine) with its reservation and notice."""
    moved = transition(from_status, _EVENT[outcome])
    held = from_status is Status.NEEDS_APPROVAL
    if moved.status is Status.CANCELLED:
        await _cancel(s, tx, str(moved.reason), actor, actor_id, held=held)
        return
    now = clock.now()
    if moved.status is Status.WAITING_GLOBAL_LIMIT:
        tx.next_check_at = now + timedelta(seconds=await setting(s, "guard.release_interval_s", 30))
        await _set(s, tx, 120, "waiting_global_limit", actor, actor_id)
        await journal_link.outcome(s, tx, actor, actor_id)
        return
    if not held:
        _ledger(s, tx, "RESERVE")
    if moved.status is Status.NEEDS_APPROVAL:
        minutes = int(await agent_settings.value(s, "approval_timeout_min", 10))
        tx.expires_at = now + timedelta(minutes=minutes)
        await _set(s, tx, 110, "needs_approval", actor, actor_id)
        await journal_link.outcome(s, tx, actor, actor_id)
        await notices.needs_approval(s, tx, minutes)
        return
    tx.next_check_at = None
    await _set(s, tx, PAYING, "paying", actor, actor_id)


# ── starting a purchase ────────────────────────────────────────────────────────────────────────────
async def _rate(ctx: AppContext, candidate_id: int) -> tuple[Decimal, str, str]:
    """Base units per one offer unit, fetched before any transaction opens (the FX source may be called)."""
    async with db.session_scope() as s:
        cand = await s.get(Candidate, candidate_id)
        if cand is None:
            raise GuardError(404, "not_found", "no such candidate")
        offer_currency = str(cand.offer_snapshot_json.get("currency") or "")
        base = (await _tenant(s)).base_currency
    if offer_currency == base:
        return Decimal(1), offer_currency, base
    snap = await fx.snapshot(ctx.settings, offer_currency)
    if snap is None:
        raise GuardError(409, "fx_unavailable", f"no current {offer_currency} rate: nothing is paid")
    return (snap.rate / snap.quantity).quantize(Decimal("0.000001")), offer_currency, base


async def _refresh_candidate(ctx: AppContext, candidate_id: int) -> None:
    async with db.session_scope() as s:
        cand = await s.get(Candidate, candidate_id)
        lot = (cand.source, cand.external_ref) if cand else None
    if lot is not None:
        await sources.refresh(ctx, *lot)


async def _refresh_tx(ctx: AppContext, tx_id: str) -> None:
    async with db.session_scope() as s:
        tx = await s.get(PaymentTransaction, tx_id)
        lot = (tx.source, tx.external_ref) if tx else None
    if lot is not None:
        await sources.refresh(ctx, *lot)


async def start(
    ctx: AppContext,
    candidate_id: int,
    *,
    key: str,
    by: str,
    user_id: str | None,
    max_minor: int | None = None,
) -> str:
    """Ask to buy a candidate; returns the transaction id. Same key → the same transaction."""
    async with db.session_scope() as s:
        existing = await _by_key(s, key)
        if by == "agent" and await halt.stopped(s):
            raise GuardError(409, "kill_switch_engaged", "the agent is stopped")
    if existing is not None:
        return existing.id
    rate, offer_currency, base = await _rate(ctx, candidate_id)
    await _refresh_candidate(ctx, candidate_id)
    async with db.session_scope() as s:
        await _lock(s)
        existing = await _by_key(s, key)
        if existing is not None:
            return existing.id
        tx_id = await _open(ctx, s, candidate_id, key, by, user_id, (rate, offer_currency, base), max_minor)
    await hold_if_needed(ctx, tx_id)
    await pay_if_ready(ctx, tx_id)
    return tx_id


async def _open(
    ctx: AppContext,
    s: AsyncSession,
    candidate_id: int,
    key: str,
    by: str,
    user_id: str | None,
    fx_: tuple[Decimal, str, str],
    max_minor: int | None,
) -> str:
    rate, offer_currency, base = fx_
    tenant = await _tenant(s)
    cand = await s.get(Candidate, candidate_id)
    if cand is None or cand.status not in BUYABLE:
        raise GuardError(409, "not_buyable", "this candidate cannot be bought now")
    req = await s.get(Request, cand.request_id)
    if req is None or cand.revision != req.revision:
        raise GuardError(409, "not_buyable", "this candidate belongs to an older version of the request")
    qty = await journal_link.remaining_qty(s, req, cand.line_no)
    if qty <= 0:
        raise GuardError(409, "already_bought", "this request (line) is already bought")
    rail = await rails.chosen(ctx, s)
    if await rails.token(ctx, s, tenant, rail) is None:
        raise GuardError(409, "no_payment_card", "the company has no saved card to pay with")
    drift = Decimal(str(await agent_settings.value(s, "max_price_drift_pct", 2)))
    seen = int(cand.offer_snapshot_json.get("price_minor") or 0)
    fresh = offers.first_check(await offers.live_offer(s, cand.source, cand.external_ref), seen, qty, drift)
    offer_total = fresh.offer_total_minor or seen * qty
    tx = PaymentTransaction(
        id=str(uuid.uuid4()),
        tenant_id=tenant.id,
        request_id=req.id,  # type: ignore[arg-type]
        line_no=cand.line_no,
        candidate_id=candidate_id,
        profile_code=req.profile_code,
        title=str(cand.offer_snapshot_json.get("title") or cand.external_ref)[:200],
        source=cand.source,
        external_ref=cand.external_ref,
        qty=qty,
        amount_minor=max(1, offers.to_base(offer_total, rate)),
        currency=base,
        offer_amount_minor=offer_total,
        offer_currency=offer_currency,
        fx_rate=rate,
        status=Status.NEW.value,
        rail=rail,
        initiated_by=by,
        created_by=user_id,
        idempotency_key=key,
    )
    if max_minor is not None and tx.amount_minor > max_minor:
        raise GuardError(409, "above_auto_limit", "above the automatic purchase amount: a person decides")
    s.add(tx)
    await s.flush()
    await _log(s, tx, None, "requested", by, user_id)
    await journal_link.started(s, req, cand, tx)
    if fresh.event is not None:
        moved = transition(Status.NEW, fresh.event)
        await _cancel(s, tx, str(moved.reason), "system", None, held=False)
        return tx.id
    await _apply(s, tx, await _decide(s, tenant, tx, req), Status.NEW, by, user_id)
    return tx.id


# ── paying ─────────────────────────────────────────────────────────────────────────────────────────
async def pay_if_ready(ctx: AppContext, tx_id: str) -> None:
    """Status -1: an amount already held on the card (110 approved) is captured; otherwise the card is
    charged. The bank is marked asked (committed) before it is asked, so it is never asked twice."""
    async with db.session_scope() as s:
        tx = await s.get(PaymentTransaction, tx_id)
        if tx is None or tx.status != PAYING or tx.bank_status not in (None, HELD):
            return
        if tx.bank_status == HELD and tx.bank_pay_id:
            tx.bank_status, pay_id, amount, rail = "capturing", tx.bank_pay_id, tx.amount_minor, tx.rail
            request = None
        else:
            rec_id = await rails.token(ctx, s, await _tenant(s), tx.rail)
            if rec_id is None:
                await _cancel(s, tx, "payment_declined", "system", None, held=True)
                return
            tx.bank_status, rail = "calling", tx.rail
            request = _charge(tx, rec_id, hold=False)  # paid at once, nothing held (ADR-0022)
    try:
        bank = rails.provider(ctx, rail)
        answer = await (bank.execute(request) if request else bank.complete(pay_id, amount))
    except PaymentUnknown as exc:
        await _bank_unknown(tx_id, str(exc))
        return
    except (PaymentRejected, rails.RailUnavailable) as exc:
        code = exc.result_code if isinstance(exc, PaymentRejected) else "rail_unavailable"
        await _bank_refused(tx_id, code or "refused")
        return
    await bank_answer(tx_id, answer)


def _charge(tx: PaymentTransaction, rec_id: str, *, hold: bool) -> ExecutePayment:
    return ExecutePayment(
        rec_id=rec_id,
        amount_minor=tx.amount_minor,
        merchant_payment_id=tx.id.replace("-", "")[:20] + ("h" if hold else ""),
        extra=tx.tenant_id[:25],
        extra2=f"tx:{tx.id}"[:40],
        pre_auth=hold,
    )


# ── 110: the amount is blocked on the card while a person decides (ADR-0028 §D) ────────────────────
async def hold_if_needed(ctx: AppContext, tx_id: str) -> None:
    """A 110 not yet held: hold the amount (pre-authorisation). Approve → capture, reject/timeout → release.
    A refused hold ends the purchase (313); an unknown answer is asked again, never assumed."""
    async with db.session_scope() as s:
        tx = await s.get(PaymentTransaction, tx_id)
        if tx is None or tx.status != 110 or tx.bank_status is not None:
            return
        if not bool(await agent_settings.value(s, "hold_on_approval", True)):
            return
        rec_id = await rails.token(ctx, s, await _tenant(s), tx.rail)
        if rec_id is None:
            return
        tx.bank_status, rail, request = "holding", tx.rail, _charge(tx, rec_id, hold=True)
    try:
        answer = await rails.provider(ctx, rail).execute(request)
    except PaymentUnknown:
        async with db.session_scope() as s:
            tx = await s.get(PaymentTransaction, tx_id)
            if tx is not None:
                tx.bank_status, tx.bank_pay_id = "hold_unknown", request.merchant_payment_id
                await _log(s, tx, tx.status, "hold_unknown", "bank", None)
        return
    except (PaymentRejected, rails.RailUnavailable):
        answer = None
    async with db.session_scope() as s:
        tx = await _locked(s, tx_id)
        if answer is not None and answer.status == HELD:
            tx.bank_pay_id, tx.bank_status = answer.pay_id, HELD
            await _log(s, tx, tx.status, "amount_held", "bank", None)
        elif tx.status == 110:
            tx.bank_status = f"hold_refused:{answer.status if answer else 'refused'}"[:60]
            await _cancel(s, tx, "payment_declined", "bank", None, held=True)


async def release_holds(ctx: AppContext) -> int:
    """Ended (313) with money still held on the card → release it at the bank. Also after an unknown hold:
    the bank is asked first, and only a confirmed hold is released."""
    async with db.session_scope() as s:
        rows = (
            await s.exec(
                select(PaymentTransaction).where(
                    PaymentTransaction.status == 313,
                    col(PaymentTransaction.bank_status).in_((HELD, "hold_unknown")),
                )
            )
        ).all()
        work = [(t.id, t.rail, str(t.bank_pay_id), t.amount_minor, t.bank_status) for t in rows]
    for tx_id, rail, pay_id, amount, state in work:
        try:
            bank = rails.provider(ctx, rail)
            if state == "hold_unknown" and (await bank.get_status(pay_id)).status != HELD:
                outcome = "no_hold"
            else:
                await bank.cancel(pay_id, amount)
                outcome = "hold_released"
        except (PaymentError, rails.RailUnavailable) as exc:
            log.warning("release of %s not done yet: %s", tx_id, exc)
            continue
        async with db.session_scope() as s:
            tx = await s.get(PaymentTransaction, tx_id)
            if tx is not None and tx.bank_status == state:
                tx.bank_status = "Released" if outcome == "hold_released" else "NoHold"
                await _log(s, tx, tx.status, outcome, "bank", None)
                if outcome == "hold_released":
                    await notices.released(s, tx)
    return len(work)


async def stop_agent(s: AsyncSession) -> int:
    """The kill switch: every purchase the agent started that has not reached the bank (110 / 120) ends
    (313 `kill_switch`) and frees the limit; held amounts are then released by `release_holds`, outside this
    transaction. Purchases a person started, and payments already at the bank, are left as they are."""
    rows = (
        await s.exec(
            select(PaymentTransaction)
            .where(PaymentTransaction.initiated_by == "agent", col(PaymentTransaction.status).in_((110, 120)))
            .with_for_update()
        )
    ).all()
    for tx in rows:
        await _cancel(s, tx, "kill_switch", "user", None, held=tx.status == 110)  # 120 holds no reservation
    return len(rows)


async def pending_holds(ctx: AppContext) -> int:
    """110 reached by a retry (120 → 110) or after a restart: hold now."""
    async with db.session_scope() as s:
        rows = (
            await s.exec(
                select(PaymentTransaction.id).where(
                    PaymentTransaction.status == 110, col(PaymentTransaction.bank_status).is_(None)
                )
            )
        ).all()
    for tx_id in rows:
        await hold_if_needed(ctx, tx_id)
    return len(rows)


# ── refund: the owner gives a paid purchase back (ADR-0028 §D) ─────────────────────────────────────
async def refund(ctx: AppContext, tx_id: str, user_id: str | None) -> None:
    async with db.session_scope() as s:
        tx = await _locked(s, tx_id)
        if tx.status != 0 or tx.bank_status != "Succeeded" or not tx.bank_pay_id:
            raise GuardError(409, "not_refundable", "only a paid purchase can be refunded")
        tx.bank_status = "refunding"
        rail, pay_id, amount = tx.rail, tx.bank_pay_id, tx.amount_minor
    try:
        await rails.provider(ctx, rail).cancel(pay_id, amount)
    except PaymentUnknown:
        async with db.session_scope() as s:
            tx = await s.get(PaymentTransaction, tx_id)
            if tx is not None:
                tx.bank_status = "refund_unknown"  # asked again by a person; never assumed refunded
        raise GuardError(502, "bank_unknown", "no answer from the bank; refund state unknown") from None
    except (PaymentRejected, rails.RailUnavailable) as exc:
        async with db.session_scope() as s:
            tx = await s.get(PaymentTransaction, tx_id)
            if tx is not None:
                tx.bank_status = "Succeeded"
        raise GuardError(409, "refund_refused", "the bank refused the refund") from exc
    async with db.session_scope() as s:
        tx = await _locked(s, tx_id)
        tx.bank_status, tx.reason = "Returned", "refunded"
        s.add(
            LedgerEntry(
                tenant_id=tx.tenant_id, transaction_id=tx.id, kind="ADJUST", amount_minor=-tx.amount_minor,
                qty=0, tags_json=limits_data.tags(tx),
            )
        )  # fmt: skip
        await _log(s, tx, tx.status, "refunded", "user", user_id)
        await notices.refunded(s, tx)


async def _bank_unknown(tx_id: str, error: str) -> None:
    """Never paid, never failed: the reservation stays until the bank is asked (GET) by the worker."""
    async with db.session_scope() as s:
        tx = await s.get(PaymentTransaction, tx_id)
        if tx is None:
            return
        tx.bank_status, tx.updated_at = "unknown", clock.now()
        await _log(s, tx, tx.status, "bank_unknown", "bank", None)
        log.warning("bank state unknown for %s: %s", tx_id, error)


async def _bank_refused(tx_id: str, code: str) -> None:
    async with db.session_scope() as s:
        tx = await s.get(PaymentTransaction, tx_id)
        if tx is None or tx.status != PAYING:
            return
        tx.bank_status = f"refused:{code}"[:60]
        await _cancel(s, tx, "payment_declined", "bank", None, held=True)


async def bank_answer(tx_id: str, bank: PaymentStatus) -> None:
    """What the bank said (execute or GET): paid → 0, refused → 313, still working → keep asking."""
    async with db.session_scope() as s:
        tx = await s.exec(select(PaymentTransaction).where(PaymentTransaction.id == tx_id).with_for_update())
        row = tx.first()
        if row is None or row.status != PAYING:
            return
        row.bank_pay_id, row.bank_status = bank.pay_id, bank.status
        if bank.status in BANK_PAID:
            await _paid(s, row, bank)
        elif bank.status in BANK_REFUSED:
            await _cancel(s, row, "payment_declined", "bank", None, held=True)


# ── 110: a person answers ──────────────────────────────────────────────────────────────────────────
async def _locked(s: AsyncSession, tx_id: str) -> PaymentTransaction:
    await _lock(s)
    tx = await s.get(PaymentTransaction, tx_id)
    if tx is None:
        raise GuardError(404, "not_found", "no such transaction")
    return tx


async def confirm(ctx: AppContext, tx_id: str, user_id: str | None) -> None:
    """110 → re-validate the offer and the limits → pay with the same transaction id (user spec §4, §5.1)."""
    await _refresh_tx(ctx, tx_id)
    async with db.session_scope() as s:
        tx = await _locked(s, tx_id)
        if tx.status != 110:
            raise GuardError(409, "not_waiting_for_approval", "this payment is not waiting for approval")
        if tx.expires_at is not None and tx.expires_at <= clock.now():
            await _cancel(s, tx, "approval_expired", "system", None, held=True)
            return
        await _confirm(s, tx, user_id)
    await pay_if_ready(ctx, tx_id)


async def _confirm(s: AsyncSession, tx: PaymentTransaction, user_id: str | None) -> None:
    fresh = offers.retry_check(
        await offers.live_offer(s, tx.source, tx.external_ref), tx.offer_amount_minor, tx.qty
    )
    if fresh.event is not None:
        await _cancel(
            s, tx, str(transition(Status.NEEDS_APPROVAL, fresh.event).reason), "system", None, held=True
        )
        return
    tx.offer_amount_minor = fresh.offer_total_minor
    tx.amount_minor = min(
        tx.amount_minor, max(1, offers.to_base(fresh.offer_total_minor, tx.fx_rate or Decimal(1)))
    )
    req = await s.get(Request, tx.request_id)
    assert req is not None
    outcome = await _decide(s, await _tenant(s), tx, req, exclude=tx.id)
    if outcome in (Outcome.WAIT, Outcome.DENY):  # the limits changed meanwhile: never pay past them
        await _cancel(s, tx, "revalidation_failed", "system", None, held=True)
        return
    transition(Status.NEEDS_APPROVAL, Event.APPROVED)
    tx.expires_at = None
    await _set(s, tx, PAYING, "approved", "user", user_id)


async def reject(tx_id: str, user_id: str | None) -> None:
    async with db.session_scope() as s:
        tx = await _locked(s, tx_id)
        if tx.status != 110:
            raise GuardError(409, "not_waiting_for_approval", "this payment is not waiting for approval")
        await _cancel(s, tx, "rejected_by_user", "user", user_id, held=True)


# ── background work (one company at a time) ────────────────────────────────────────────────────────
async def expire_overdue() -> int:
    """110 past its window → 313, the reservation let go (user spec §5.3, every 15–30 s)."""
    async with db.session_scope() as s:
        rows = (
            await s.exec(
                select(PaymentTransaction)
                .where(PaymentTransaction.status == 110, col(PaymentTransaction.expires_at) <= clock.now())
                .with_for_update(skip_locked=True)
            )
        ).all()
        for tx in rows:
            await _cancel(s, tx, "approval_expired", "system", None, held=True)
        return len(rows)


async def retry_waiting(ctx: AppContext) -> int:
    """120 whose time to look has come: room in the overall limit → re-validate → pay (or 110 / 313)."""
    ready: list[str] = []
    async with db.session_scope() as s:
        due = select(PaymentTransaction).where(
            PaymentTransaction.status == 120, col(PaymentTransaction.next_check_at) <= clock.now()
        )
        lots = {(tx.source, tx.external_ref) for tx in (await s.exec(due)).all()}
    for source, ref in lots:  # live offers asked again before the decision, outside any transaction
        await sources.refresh(ctx, source, ref)
    async with db.session_scope() as s:
        await _lock(s)
        now = clock.now()
        rows = (
            await s.exec(
                select(PaymentTransaction).where(
                    PaymentTransaction.status == 120, col(PaymentTransaction.next_check_at) <= now
                )
            )
        ).all()
        max_wait = timedelta(hours=await setting(s, "guard.max_wait_h", 24))
        for tx in rows:
            if await _retry_one(s, tx, now - tx.created_at > max_wait):
                ready.append(tx.id)
    for tx_id in ready:
        await pay_if_ready(ctx, tx_id)
    return len(rows)


async def _retry_one(s: AsyncSession, tx: PaymentTransaction, too_old: bool) -> bool:
    if too_old:
        await _cancel(s, tx, "max_wait_exceeded", "system", None, held=False)
        return False
    req = await s.get(Request, tx.request_id)
    assert req is not None
    outcome = await _decide(s, await _tenant(s), tx, req)
    if outcome is Outcome.WAIT:
        tx.next_check_at = clock.now() + timedelta(seconds=await setting(s, "guard.release_interval_s", 30))
        return False
    fresh = offers.retry_check(
        await offers.live_offer(s, tx.source, tx.external_ref), tx.offer_amount_minor, tx.qty
    )
    if fresh.event is not None:
        await _cancel(
            s,
            tx,
            str(transition(Status.WAITING_GLOBAL_LIMIT, fresh.event).reason),
            "system",
            None,
            held=False,
        )
        return False
    await _apply(s, tx, outcome, Status.WAITING_GLOBAL_LIMIT, "system", None)
    return tx.status == PAYING


async def ask_bank(ctx: AppContext) -> int:
    """-1 transactions the bank has not settled yet: ask (GET) before anything else; never re-send."""
    async with db.session_scope() as s:
        rows = (
            await s.exec(
                select(PaymentTransaction).where(
                    PaymentTransaction.status == PAYING, col(PaymentTransaction.bank_pay_id).is_not(None)
                )
            )
        ).all()
        work = [(t.id, t.bank_pay_id, t.rail) for t in rows]
    for tx_id, pay_id, rail in work:
        try:
            await bank_answer(tx_id, await rails.provider(ctx, rail).get_status(str(pay_id)))
        except Exception:  # still unknown: try again next round, never assume
            log.warning("bank status for %s still unknown", tx_id)
    return len(work)


async def stalled(ctx: AppContext) -> int:
    """-1 never sent to the bank (the process stopped in between): send now. 'calling' stays untouched."""
    async with db.session_scope() as s:
        cutoff = clock.now() - timedelta(seconds=30)
        rows = (
            await s.exec(
                select(PaymentTransaction.id).where(
                    PaymentTransaction.status == PAYING,
                    col(PaymentTransaction.bank_status).is_(None),
                    col(PaymentTransaction.updated_at) < cutoff,
                )
            )
        ).all()
    for tx_id in rows:
        await pay_if_ready(ctx, tx_id)
    return len(rows)


# ── reading for the screens ────────────────────────────────────────────────────────────────────────
def view(tx: PaymentTransaction) -> dict[str, Any]:
    return {
        "id": tx.id,
        "request_id": tx.request_id,
        "line_no": tx.line_no,
        "candidate_id": tx.candidate_id,
        "title": tx.title,
        "source": tx.source,
        "external_ref": tx.external_ref,
        "qty": tx.qty,
        "amount_minor": str(tx.amount_minor),
        "currency": tx.currency,
        "offer_amount_minor": str(tx.offer_amount_minor),
        "offer_currency": tx.offer_currency,
        "status": tx.status,
        "reason": tx.reason,
        "expires_at": tx.expires_at,
        "settled_at": tx.settled_at,
        "initiated_by": tx.initiated_by,
        "rail": tx.rail,
        "bank_status": tx.bank_status,
        "refundable": tx.status == 0
        and tx.bank_status == "Succeeded"
        and bool(tx.bank_pay_id)
        and tx.rail != "solana",  # a settled USDC payment cannot be given back (ADR-0016 §7)
        "checks": tx.checks_json,
        "created_at": tx.created_at,
    }
