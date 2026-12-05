"""Proposal → signed quote → Cart Mandate → Decision Binding → Policy Engine → approval or payment
(spec §5.3 steps 5–10). The policy is evaluated again right before paying: state may have changed.
"""

from __future__ import annotations

import logging
from datetime import datetime
from decimal import Decimal
from typing import Any, Literal

from sqlmodel import col, select
from sqlmodel.ext.asyncio.session import AsyncSession

from control_plane import clock, db, tenancy
from control_plane.agent.tools import Proposal
from control_plane.approvals import service as approvals
from control_plane.audit import chain
from control_plane.canonical import content_hash
from control_plane.context import AppContext
from control_plane.errors import not_found
from control_plane.firewall.binding import BindingResult, Candidate, CandidateLine, OfferFacts, bind
from control_plane.fx.convert import quote_in_gel
from control_plane.ids import new_id
from control_plane.mandates import service as mandates
from control_plane.mandates.schema import CartLine, CartMandate, FxQuote, IntentMandate, Settlement
from control_plane.merchants_client.client import MerchantToolError, MerchantUnavailable
from control_plane.models import (
    Cart,
    Intent,
    KillSwitch,
    Mandate,
    Merchant,
    Offer,
    Payment,
    PaymentMethod,
    PolicyDecision,
    RailState,
    RepeatOrder,
    Run,
    RunStep,
    User,
)
from control_plane.money import fmt_gel, to_major, to_minor
from control_plane.payments import service as payments
from control_plane.policy.engine import evaluate
from control_plane.policy.types import CartState, PolicyInput, PolicyResult, RailReadiness, RegistryEntry
from control_plane.rails import router
from control_plane.spend import spend_state

log = logging.getLogger("purchase")


async def _offers(s: AsyncSession, run_id: str) -> dict[tuple[str, str], Offer]:
    rows = (await s.exec(select(Offer).where(Offer.run_id == run_id))).all()
    return {(o.merchant_id, o.sku): o for o in rows}


async def trust_map(s: AsyncSession, run_id: str) -> dict[str, int]:
    """Registry trust, zeroed for a merchant whose data carried a strong injection in this run."""
    trust = {m.id: m.trust for m in await mandates.known_merchants(s)}
    raws = (await s.exec(select(Offer).where(Offer.run_id == run_id, col(Offer.raw_ref).is_not(None)))).all()
    for o in raws:
        if {"instruction", "hidden_unicode"} & set(o.risk_flags):
            trust[o.merchant_id] = 0
    return trust


def _candidates(p: Proposal) -> list[Candidate]:
    chosen = Candidate(tuple(CandidateLine(p.merchant, ln["sku"], ln["qty"]) for ln in p.lines))
    alts = [
        Candidate(tuple(CandidateLine(a["merchant"], a["sku"], int(a["qty"])) for a in alt))
        for alt in p.alternatives
    ]
    return [chosen, *alts]


def _facts(offers: dict[tuple[str, str], Offer]) -> dict[tuple[str, str], OfferFacts]:
    return {
        k: OfferFacts(
            o.merchant_id,
            o.sku,
            o.category,
            o.price_minor,
            o.stock,
            o.delivery_days,
            o.quality,
            tuple(o.risk_flags),
        )
        for k, o in offers.items()
    }


async def _step(
    s: AsyncSession, run_id: str, kind: str, name: str, result: str, data: dict | None = None
) -> None:
    s.add(RunStep(run_id=run_id, kind=kind, name=name, result=result, data=data))


async def _block(s: AsyncSession, run: Run, reason: str, status: str = "blocked") -> None:
    run.status, run.blocked_reason, run.updated_at = status, reason, clock.now()


async def process(ctx: AppContext, run_id: str, proposal: Proposal) -> None:
    async with db.session_scope() as s:
        run = await s.get(Run, run_id)
        if run is None:
            raise not_found("run")
        mandate = await mandates.require_active(s)
        body = mandates.body_of(mandate)
        offers = await _offers(s, run_id)
        binding = bind(
            _candidates(proposal),
            0,
            proposal.score,
            _facts(offers),
            await trust_map(s, run_id),
            body.terms.weights,
            body.terms.constraints.max_delivery_days,
        )
        await _step(
            s,
            run_id,
            "policy",
            "decision_binding",
            f"{binding.status} · code={binding.recomputed_score} agent={binding.agent_score}",
            binding.as_json(),
        )
        await chain.append(
            s,
            "policy",
            "binding.computed",
            binding.as_json() | {"candidates": len(binding.scored)},
            run_id=run_id,
        )
        search_total = sum(
            offers[(proposal.merchant, ln["sku"])].price_minor * ln["qty"]
            for ln in proposal.lines
            if (proposal.merchant, ln["sku"]) in offers
        )
    try:
        signed = await ctx.merchants.call(
            proposal.merchant, "create_checkout", {"lines": proposal.lines, "buyer_ref": run_id}
        )
    except (MerchantUnavailable, MerchantToolError) as exc:
        async with db.session_scope() as s:
            run = await s.get(Run, run_id)
            assert run is not None
            await _block(s, run, "checkout_failed")
            await chain.append(s, "merchant", "checkout.failed", {"error": str(exc)[:200]}, run_id=run_id)
        return
    async with db.session_scope() as s:
        cart = await _make_cart(ctx, s, run_id, proposal, signed, offers, binding, search_total)
        if cart is None:  # foreign-currency quote without a frozen rate: never guess one (ADR-0014)
            run = await s.get(Run, run_id)
            assert run is not None
            await _block(s, run, "fx_unavailable")
            await chain.append(s, "system", "fx.unavailable", {"merchant": proposal.merchant}, run_id=run_id)
            return
        decision = await evaluate_cart(ctx, s, cart)
        await _record_decision(ctx, s, cart, decision)
        cart_id, verdict = cart.id, decision.decision
    if verdict == "allow":
        await payments.pay_cart(ctx, run_id, cart_id)


async def _make_cart(
    ctx: AppContext,
    s: AsyncSession,
    run_id: str,
    p: Proposal,
    signed: dict[str, Any],
    offers: dict[tuple[str, str], Offer],
    binding: BindingResult,
    search_total: int,
) -> Cart | None:
    quote, intent_row = signed["quote"], (await s.exec(select(Intent).where(Intent.run_id == run_id))).one()
    merchant = await s.get(Merchant, p.merchant)
    fx = _fx_terms(quote, merchant.currency if merchant else "GEL", offers, p.merchant)
    if fx is False:
        return None
    units, total = fx[1] if fx else ({}, Decimal(quote["total"]))
    lines = []
    for q in quote["lines"]:
        o = offers.get((p.merchant, q["sku"]))
        lines.append(
            CartLine(
                sku=q["sku"],
                title=o.title if o else q["sku"],
                category=o.category if o else "unknown",
                qty=int(q["qty"]),
                unit_price=to_major(units[q["sku"]]) if fx else Decimal(q["unit_price"]),
                quality=o.quality if o else 0,
                delivery_days=o.delivery_days if o else 99,
            )
        )
    settlement = await _route(ctx, s, run_id, merchant, quote, to_minor(total))
    body = CartMandate(
        id=new_id("cart"),
        intent=intent_row.id,
        intent_hash=intent_row.body_hash,
        merchant_id=p.merchant,
        payee=quote["payee"],
        lines=lines,
        total=total,
        fx=fx[0] if fx else None,
        settlement=settlement,
        delivery_days=int(quote["delivery_days"]),
        merchant_quote_id=quote["quote_id"],
        merchant_signature=signed["signature"],
        price_valid_until=datetime.fromisoformat(quote["price_valid_until"]),
        agent_score=p.score,
        agent_rationale=p.rationale,
    )
    payload = body.signed_payload()
    cart = Cart(
        id=body.id,
        run_id=run_id,
        intent_id=intent_row.id,
        merchant_id=p.merchant,
        payee=body.payee,
        body_json=payload | {"quote": quote},
        total_minor=to_minor(body.total),
        search_total_minor=search_total,
        quote_id=body.merchant_quote_id,
        merchant_sig=body.merchant_signature,
        price_valid_until=body.price_valid_until,
        delivery_days=body.delivery_days,
        agent_score=p.score,
        rationale=p.rationale,
        binding_json=binding.as_json(),
        cart_hash=content_hash(payload),
    )
    s.add(cart)
    await s.flush()
    await chain.append(
        s,
        "system",
        "cart.created",
        {
            "cart_id": cart.id,
            "cart_hash": cart.cart_hash,
            "total": fmt_gel(cart.total_minor),
            "merchant": p.merchant,
        },
        run_id=run_id,
    )
    return cart


async def _route(
    ctx: AppContext, s: AsyncSession, run_id: str, merchant: Merchant | None, quote: dict, total_minor: int
) -> Settlement | None:
    """RailRouter (spec-solana §2.4): code picks the rail from data; the choice is signed into the cart."""
    mandate = await mandates.require_active(s)
    terms = mandates.body_of(mandate).terms
    usdc = quote.get("usdc") if isinstance(quote.get("usdc"), dict) else None
    sol = await rail_readiness(ctx, s)
    owner = (await s.exec(select(User).where(User.role == "owner").order_by(col(User.created_at)))).first()
    spend = await spend_state(s)
    choice = router.choose(
        router.RailFacts(
            mandate_rails=tuple(terms.allowed_rails),
            merchant_rails=tuple(merchant.accepted_rails) if merchant else ("tbc",),
            card_ready=bool(mandate.rec_id_enc),
            solana_ready=sol.method_active and not sol.halted,
            has_usdc_price=usdc is not None and bool(merchant and merchant.solana_wallet),
            total_gel_minor=total_minor,
            bank_tx_cap_minor=terms.limits.minor("bank_tx_cap"),
            bank_day_left_minor=terms.limits.minor("bank_daily_cap") - spend.today_card_minor,
            preferred=owner.preferred_rail if owner else None,
        )
    )
    await chain.append(
        s,
        "policy",
        "rail.chosen",
        {"rail": choice.rail, "reason": choice.reason, "candidates": list(choice.candidates)},
        run_id=run_id,
    )
    if choice.rail != "solana" or usdc is None or merchant is None or ctx.solana is None:
        return None
    return Settlement(
        cluster=ctx.solana.cluster,
        mint=str(ctx.solana.mint),
        to=merchant.solana_wallet or "",  # R3: the registry, never the quote's `pay_to` or merchant text
        amount=Decimal(usdc["total"]),
        unit_prices={k: Decimal(v) for k, v in usdc["unit_prices"].items()},
    )


async def _repeat_cap(s: AsyncSession, run: Run) -> int | None:
    """A Human-Not-Present run (US-16) carries its repeat order's cap; a missing order fails closed to 0."""
    if run.mode != "hnp":
        return None
    order = await s.get(RepeatOrder, run.repeat_id) if run.repeat_id else None
    return order.max_total_minor if order else 0


async def rail_readiness(ctx: AppContext, s: AsyncSession) -> RailReadiness:
    if ctx.solana is None:
        return RailReadiness()
    owner = (await s.exec(select(User).where(User.role == "owner").order_by(col(User.created_at)))).first()
    method = (
        (
            await s.exec(
                select(PaymentMethod).where(
                    PaymentMethod.user_id == owner.id,
                    PaymentMethod.rail == "solana",
                    PaymentMethod.status == "active",
                )
            )
        ).first()
        if owner
        else None
    )
    state = await s.get(RailState, "solana")
    return RailReadiness(
        method_active=method is not None,
        halted=bool(state and state.halted),
        mint=str(ctx.solana.mint),
        cluster=ctx.solana.cluster,
        max_order_base=int(ctx.solana.settings.solana_max_order_usdc * 1_000_000),
    )


def _fx_terms(
    quote: dict[str, Any], registry_currency: str, offers: dict[tuple[str, str], Offer], merchant_id: str
) -> tuple[FxQuote, tuple[dict[str, int], Decimal]] | Literal[False] | None:
    """None = GEL cart; False = foreign quote but no rate frozen in this run; else the FX terms + GEL prices.

    A quote in a currency other than the registry's is left unconverted: the policy then denies it.
    """
    if registry_currency == "GEL" or quote.get("currency") != registry_currency:
        return None
    frozen = next(
        (o for o in offers.values() if o.merchant_id == merchant_id and o.fx_rate is not None), None
    )
    if frozen is None or frozen.fx_quantity is None or frozen.fx_date is None or frozen.fx_rate is None:
        return False
    units, total_minor = quote_in_gel(quote, frozen.fx_rate, frozen.fx_quantity)
    terms = FxQuote(
        currency=registry_currency,  # type: ignore[arg-type]
        total_original=Decimal(quote["total"]),
        rate=frozen.fx_rate,
        quantity=frozen.fx_quantity,
        rate_date=frozen.fx_date,
    )
    return terms, (units, to_major(total_minor))


async def evaluate_cart(ctx: AppContext, s: AsyncSession, cart: Cart) -> PolicyResult:
    """Build PolicyInput from the database (never from the agent) and run the 8 checks."""
    run = await s.get(Run, cart.run_id)
    assert run is not None
    mandate = (
        await s.exec(
            select(Mandate).where(Mandate.id == run.mandate_id, Mandate.version == run.mandate_version)
        )
    ).one()
    intent_row = await s.get(Intent, cart.intent_id)
    assert intent_row is not None
    body_json = {k: v for k, v in cart.body_json.items() if k != "quote"}
    merchant = await s.get(Merchant, cart.merchant_id)
    ks = await s.get(KillSwitch, tenancy.require())
    prior = (
        await s.exec(
            select(Payment)
            .where(Payment.status == "Succeeded", Payment.purpose == "purchase", Payment.cart_id != cart.id)
            .join(Cart, Cart.id == Payment.cart_id)
            .where(Cart.merchant_id == cart.merchant_id)
        )
    ).first()
    return evaluate(
        PolicyInput(
            mandate=mandates.state_of(ctx, mandate),
            cart=CartState(
                body=CartMandate.model_validate(body_json),
                cart_hash=cart.cart_hash,
                intent=IntentMandate.model_validate(intent_row.body_json),
                intent_hash=intent_row.body_hash,
                quote_payload=cart.body_json["quote"],
                search_total_minor=cart.search_total_minor,
            ),
            registry=RegistryEntry(
                merchant.id,
                merchant.payee,
                merchant.public_key_b64,
                merchant.active,
                merchant.currency,
                tuple(merchant.accepted_rails or ("tbc",)),
                merchant.solana_wallet,
            )
            if merchant
            else None,
            spend=await spend_state(s, mandate.id),
            solana=await rail_readiness(ctx, s),
            repeat_cap_minor=await _repeat_cap(s, run),
            kill_switch_engaged=bool(ks and ks.engaged),
            binding=BindingResult.from_json(cart.binding_json),
            merchant_is_new=prior is None,
            now=clock.now(),
        )
    )


async def _record_decision(ctx: AppContext, s: AsyncSession, cart: Cart, decision: PolicyResult) -> None:
    run = await s.get(Run, cart.run_id)
    assert run is not None
    s.add(
        PolicyDecision(
            cart_id=cart.id,
            decision=decision.decision,
            checks_json=[c.as_json() for c in decision.checks],
            risk_score=decision.risk_score,
        )
    )
    failed = [c.id for c in decision.checks if c.status != "pass"]
    await _step(
        s,
        run.id,
        "policy",
        "policy_engine",
        f"{decision.decision} · {', '.join(failed) or f'all {len(decision.checks)} passed'}",
        decision.as_json(),
    )
    await chain.append(
        s,
        "policy",
        f"policy.{decision.decision}",
        {"cart_id": cart.id, "failed": failed, "risk": decision.risk_score},
        run_id=run.id,
    )
    if decision.decision == "deny":
        await _block(s, run, f"policy:{decision.blocked_by}")
        await chain.append(
            s,
            "policy",
            "security.blocked",
            {
                "layer": decision.blocked_by,
                "cart_id": cart.id,
                "also_denied": decision.also_denied,
                "detail": decision.checks[[c.id for c in decision.checks].index(decision.blocked_by)].detail,
            },
            run_id=run.id,
        )
        if ctx.notifier and run.attack_scenario:
            await ctx.notifier.notify(
                s, "attack_blocked", f"TrustZenix: attack blocked by {decision.blocked_by}"
            )
    elif decision.decision == "needs_approval":
        await approvals.request(ctx, s, run, cart, decision)


async def pay_after_approval(ctx: AppContext, approval_cart_id: str) -> dict[str, Any]:
    """Re-check the policy at the moment of payment; an approval covers needs_approval, never a deny."""
    async with db.session_scope() as s:
        cart = await s.get(Cart, approval_cart_id)
        if cart is None:
            raise not_found("cart")
        decision = await evaluate_cart(ctx, s, cart)
        if decision.decision == "deny":
            await _record_decision(ctx, s, cart, decision)
            return {"status": "blocked", "blocked_by": decision.blocked_by}
        run_id = cart.run_id
    return await payments.pay_cart(ctx, run_id, approval_cart_id)
