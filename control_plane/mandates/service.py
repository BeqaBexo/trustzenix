"""Mandate lifecycle (spec §6.4, §6.5): sign → bind card once (0.10 GEL hold, released) → active.

Changing the mandate creates version+1; the previous one becomes `superseded` and its open runs are cancelled.
"""

from __future__ import annotations

from datetime import timedelta

from sqlmodel import col, select
from sqlmodel.ext.asyncio.session import AsyncSession

from control_plane import clock
from control_plane.audit import chain
from control_plane.canonical import content_hash
from control_plane.context import OWNER_KEY_ID, AppContext
from control_plane.errors import AppError, conflict, not_found
from control_plane.ids import new_id
from control_plane.mandates.schema import MandateTerms, Principal, StandingMandate
from control_plane.mandates.signer import sign_payload
from control_plane.models import Mandate, Merchant, Payment, Run
from control_plane.payments.base import CreatePayment, PaymentError
from control_plane.policy.types import MandateState

AGENT_ID = "agent_procure_01"
PRINCIPAL = Principal(business="Cafe Sadarbazo", person="Nino B.", role="manager")
BINDING_AMOUNT_MINOR = 10  # 0.10 GEL


async def known_merchants(s: AsyncSession) -> list[Merchant]:
    return list((await s.exec(select(Merchant).where(Merchant.active == True))).all())  # noqa: E712


async def active(s: AsyncSession) -> Mandate | None:
    return (
        await s.exec(select(Mandate).where(Mandate.agent_id == AGENT_ID, Mandate.status == "active"))
    ).first()


async def require_active(s: AsyncSession) -> Mandate:
    m = await active(s)
    if m is None:
        raise conflict("no_active_mandate", "there is no active mandate")
    return m


def body_of(m: Mandate) -> StandingMandate:
    return StandingMandate.model_validate(m.body_json)


def state_of(ctx: AppContext, m: Mandate) -> MandateState:
    """Verification material for the Policy Engine. The body is re-parsed from the DB on every check."""
    return MandateState(
        body=body_of(m),
        status=m.status,
        body_hash=m.body_hash,
        signature=m.signature,
        public_key_b64=ctx.keys.public_b64(m.key_id),
    )


async def create_and_bind(
    ctx: AppContext, s: AsyncSession, terms: MandateTerms
) -> tuple[Mandate, str | None]:
    """Sign the new version and start card binding. Returns (mandate, approval_url or None)."""
    previous = await active(s)
    pending = (await s.exec(select(Mandate).where(Mandate.status == "pending_card"))).all()
    for p in pending:  # an abandoned binding attempt never becomes active
        p.status = "revoked"
    latest = (await s.exec(select(Mandate).order_by(col(Mandate.version).desc()).limit(1))).first()
    mandate_id = previous.id if previous else new_id("mnd", 5)
    version = (latest.version + 1) if latest else 1
    body = StandingMandate(
        id=mandate_id, version=version, principal=PRINCIPAL, agent_id=AGENT_ID, terms=terms
    )
    payload = body.signing_payload()
    m = Mandate(
        id=mandate_id,
        version=version,
        agent_id=AGENT_ID,
        status="pending_card",
        body_json=payload,
        body_hash=content_hash(payload),
        signature=sign_payload(ctx.keys.load(OWNER_KEY_ID), payload),
        key_id=OWNER_KEY_ID,
    )
    s.add(m)
    await s.flush()
    await chain.append(
        s,
        "human",
        "mandate.signed",
        {"mandate_id": m.id, "version": version, "body_hash": m.body_hash, "alg": "Ed25519"},
    )
    if ctx.settings.tbc_agent_mode == "redirect":
        await _activate(ctx, s, m, rec_id=None, card_mask=None)
        return m, None
    return m, await _start_binding(ctx, s, m, terms)


async def _start_binding(ctx: AppContext, s: AsyncSession, m: Mandate, terms: MandateTerms) -> str:
    mpid = f"bind{m.version}{m.body_hash[7:19]}"
    req = CreatePayment(
        amount_minor=BINDING_AMOUNT_MINOR,
        merchant_payment_id=mpid,
        extra=m.id[:25],
        extra2=f"bind:{m.version}",
        description="Mandate activation",
        language=ctx.settings.default_lang,
        pre_auth=True,
        save_card=True,
        save_card_to_date=clock.local(terms.valid_until).strftime("%m%y"),
        return_url=f"{ctx.settings.public_base_url}/mandate?binding={m.pk}",
    )
    try:
        created = await ctx.payments.create_payment(req)
    except PaymentError as exc:
        raise AppError(502, "bank_unavailable", f"card binding could not start: {exc}") from exc
    m.binding_pay_id = created.pay_id
    s.add(
        Payment(
            id=new_id("pay"),
            mandate_id=m.id,
            purpose="card_binding",
            provider=ctx.payments.name,
            pay_id=created.pay_id,
            merchant_payment_id=mpid,
            status=created.status,
            amount_minor=BINDING_AMOUNT_MINOR,
            raw_last_json=created.raw,
        )
    )
    await chain.append(s, "bank", "mandate.binding_started", {"mandate_id": m.id, "pay_id": created.pay_id})
    if not created.approval_url:
        raise AppError(502, "bank_no_approval_url", "bank did not return an approval URL")
    return created.approval_url


async def finalize_binding(ctx: AppContext, s: AsyncSession, m: Mandate) -> Mandate:
    """After the owner entered the card on the bank page: re-read status (never trust the redirect)."""
    if m.status != "pending_card" or not m.binding_pay_id:
        return m
    status = await ctx.payments.get_status(m.binding_pay_id)
    payment = (await s.exec(select(Payment).where(Payment.pay_id == m.binding_pay_id))).first()
    if payment:
        payment.status, payment.raw_last_json, payment.updated_at = status.status, status.raw, clock.now()
    if status.status in ("Failed", "Expired"):
        m.status = "revoked"
        await chain.append(s, "bank", "mandate.binding_failed", {"mandate_id": m.id, "status": status.status})
        return m
    if status.status != "WaitingConfirm" or not status.rec_id:
        return m  # still waiting for the owner
    await ctx.payments.cancel(m.binding_pay_id, None)  # release the 0.10 GEL hold immediately
    if payment:
        payment.status, payment.returned_minor = "Returned", BINDING_AMOUNT_MINOR
    await _activate(ctx, s, m, rec_id=status.rec_id, card_mask=status.card_mask)
    return m


async def _activate(
    ctx: AppContext, s: AsyncSession, m: Mandate, *, rec_id: str | None, card_mask: str | None
) -> None:
    previous = await active(s)
    if previous and previous.pk != m.pk:
        previous.status = "superseded"
        await s.flush()  # release the one-active-per-agent unique index before activating
        await _cancel_open_runs(s, previous.id, previous.version, "mandate_superseded")
    m.rec_id_enc = ctx.encrypt(rec_id) if rec_id else None
    m.card_mask = f"•••• {card_mask[-4:]}" if card_mask else None
    if previous and previous.pk != m.pk and not m.flitt_token_enc:  # the Flitt card is a separate card
        m.flitt_token_enc, m.flitt_card_mask = previous.flitt_token_enc, previous.flitt_card_mask
    m.status, m.activated_at = "active", clock.now()
    await chain.append(
        s, "system", "mandate.activated", {"mandate_id": m.id, "version": m.version, "card": m.card_mask}
    )


async def _cancel_open_runs(s: AsyncSession, mandate_id: str, version: int, reason: str) -> None:
    open_runs = (
        await s.exec(
            select(Run).where(
                Run.mandate_id == mandate_id,
                Run.mandate_version == version,
                col(Run.status).in_(("running", "awaiting_owner", "awaiting_approval")),
            )
        )
    ).all()
    for run in open_runs:
        run.status, run.blocked_reason, run.updated_at = "cancelled", reason, clock.now()


async def revoke(ctx: AppContext, s: AsyncSession, pk: int, reason: str) -> Mandate:
    m = await s.get(Mandate, pk)
    if m is None:
        raise not_found("mandate")
    if m.status not in ("active", "pending_card"):
        raise conflict("mandate_not_revocable", f"mandate is {m.status}")
    from control_plane.payments.service import revoke_everything

    await revoke_everything(ctx, s, actor="human", reason=reason, delete_card_of=m)
    m.status = "revoked"
    await _cancel_open_runs(s, m.id, m.version, "mandate_revoked")
    await chain.append(
        s, "human", "mandate.revoked", {"mandate_id": m.id, "version": m.version, "reason": reason}
    )
    return m


def summary(m: Mandate) -> dict:
    body = body_of(m)
    return {
        "pk": m.pk,
        "id": m.id,
        "version": m.version,
        "status": m.status,
        "card_mask": m.card_mask,
        "body_hash": m.body_hash,
        "key_id": m.key_id,
        "terms": body.terms.model_dump(mode="json"),
        "principal": body.principal.model_dump(),
        "activated_at": m.activated_at,
    }


def intent_expiry(ctx: AppContext) -> timedelta:
    return timedelta(seconds=ctx.settings.intent_ttl_s)
