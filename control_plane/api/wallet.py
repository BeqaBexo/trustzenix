"""Payment methods and the Solana rail (spec-solana §5.2, ADR-0016).

Linking or changing a method needs step-up (spec-solana §3); transactions the user's wallet signs are built
here and co-signed only if their bytes are exactly what we issued. Money endpoints take an Idempotency-Key.
"""

from __future__ import annotations

from typing import Literal

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field
from sqlmodel import col, select

from control_plane import db
from control_plane.audit import chain
from control_plane.context import get_context
from control_plane.errors import AppError, not_found
from control_plane.mandates import service as mandates
from control_plane.models import Cart, Payment, PaymentMethod, RailState, SolanaTx, User
from control_plane.rails.solana import methods, ops
from control_plane.rails.solana.amounts import fmt_usdc, to_base_units
from control_plane.rails.solana.localnet import LocalnetClient
from control_plane.rails.solana.runtime import SolanaRail
from control_plane.security import (
    CurrentPrincipal,
    Operator,
    Principal,
    ensure_step_up,
    idempotency_key,
    idempotent,
)

router = APIRouter(tags=["payment methods"])


class AddressIn(BaseModel):
    address: str = Field(min_length=32, max_length=44)


class SignatureIn(BaseModel):
    challenge_id: str = Field(max_length=40)
    signature: str = Field(max_length=200)  # base64 ed25519


class MethodIn(BaseModel):
    method_id: str = Field(max_length=40)


class SignedTxIn(BaseModel):
    method_id: str = Field(max_length=40)
    challenge_id: str = Field(max_length=40)
    transaction: str = Field(max_length=4000)  # base64, signed by the wallet


class PreferredIn(BaseModel):
    rail: Literal["tbc", "solana"]


class HaltIn(BaseModel):
    halted: bool


def _rail() -> SolanaRail:
    rail = get_context().solana
    if rail is None:
        raise AppError(404, "rail_disabled", "the Solana rail is not enabled")
    return rail


async def _user_id(who: Principal) -> str:
    if who.user_id:
        return who.user_id
    async with db.session_scope() as s:  # operator token: the tenant owner (single-tenant demo)
        user = (await s.exec(select(User).where(User.role == "owner").order_by(col(User.created_at)))).first()
        if user is None:
            raise not_found("owner")
        return user.id


async def _budget_base() -> int:
    """The allowance = the active mandate's signed budget_usdc (spec §3.5)."""
    async with db.session_scope() as s:
        terms = mandates.body_of(await mandates.require_active(s)).terms
    if terms.rails is None or "solana" not in terms.rails.allowed:
        raise AppError(409, "mandate_without_solana", "allow the Solana rail in the mandate first")
    return to_base_units(terms.rails.budget_usdc)


def _method_view(m: PaymentMethod, rail: SolanaRail) -> dict:
    return {
        "id": m.id,
        "rail": m.rail,
        "mode": m.mode,
        "display": m.display,
        "address": m.sol_owner,
        "status": m.status,
        "delegated_usdc": fmt_usdc(m.delegated_base) if m.mode == "delegate" else None,
        "explorer": rail.explorer_address(m.sol_owner),
        "created_at": m.created_at.isoformat(),
        "last_used_at": m.last_used_at.isoformat() if m.last_used_at else None,
    }


@router.get("/settings/payments")
async def payment_settings(who: Principal = CurrentPrincipal) -> dict:
    ctx, user_id = get_context(), await _user_id(who)
    async with db.session_scope() as s:
        user = await s.get(User, user_id)
        mandate = await mandates.active(s)
        terms = mandates.body_of(mandate).terms if mandate else None
        card = {"mask": mandate.card_mask, "bound": bool(mandate.rec_id_enc)} if mandate else None
        flitt = None
        if ctx.flitt is not None:
            simulated = ctx.flitt.name == "flitt_mock"
            flitt = {
                "mask": mandate.flitt_card_mask if mandate else None,
                "bound": bool(mandate and mandate.flitt_token_enc),
                "simulated": simulated,
                "can_bind": mandate is not None,
            }
        state = await s.get(RailState, "solana")
        listed = await methods.listing(s, user_id) if ctx.solana else []
        spent = 0
        if mandate and ctx.solana:
            from control_plane.spend import usdc_spent

            spent = await usdc_spent(s, mandate.id)
    rail = ctx.solana
    balance = None
    active = next((m for m in listed if m.status == "active"), None)
    if rail and active:
        info = await rail.client.token_account(active.sol_ata)
        balance = fmt_usdc(info.amount) if info else "0.00"
    return {
        "preferred_rail": user.preferred_rail if user else "tbc",
        "card": card,
        "flitt": flitt,
        "mandate_rails": terms.allowed_rails if terms else ["tbc"],
        "budget_usdc": f"{terms.rails.budget_usdc:.2f}" if terms and terms.rails else None,
        "spent_usdc": fmt_usdc(spent),
        "solana": None
        if rail is None
        else {
            "cluster": rail.cluster,
            "simulated": isinstance(rail.client, LocalnetClient),
            "halted": bool(state and state.halted),
            "halt_reason": state.reason if state else None,
            "balance_usdc": balance,
            "methods": [_method_view(m, rail) for m in listed],
        },
    }


@router.post("/settings/payments/preferred")
async def set_preferred(body: PreferredIn, who: Principal = CurrentPrincipal) -> dict:
    await methods.set_preferred(await _user_id(who), body.rail)
    return {"preferred_rail": body.rail}


@router.post("/wallet/solana/managed")
async def link_managed(who: Principal = CurrentPrincipal, key: str = Depends(idempotency_key)) -> dict:
    ensure_step_up(who)
    rail, user_id = _rail(), await _user_id(who)

    async def handler() -> dict:
        return _method_view(await methods.link_managed(rail, user_id), rail)

    return await idempotent(key, f"wallet-managed:{user_id}", {}, handler)


@router.delete("/wallet/solana/methods/{method_id}")
async def remove_managed(method_id: str, who: Principal = CurrentPrincipal) -> dict:
    ensure_step_up(who)
    await methods.remove_managed(await _user_id(who), method_id)
    return {"status": "revoked"}


@router.post("/wallet/solana/challenge")
async def challenge(body: AddressIn, who: Principal = CurrentPrincipal) -> dict:
    ensure_step_up(who)
    return await methods.challenge(_rail(), await _user_id(who), body.address)


@router.post("/wallet/solana/verify")
async def verify_ownership(body: SignatureIn, who: Principal = CurrentPrincipal) -> dict:
    rail = _rail()
    m = await methods.prove_ownership(rail, await _user_id(who), body.challenge_id, body.signature)
    return _method_view(m, rail)


@router.post("/wallet/solana/approve/build")
async def approve_build(body: MethodIn, who: Principal = CurrentPrincipal) -> dict:
    ensure_step_up(who)
    return await methods.build_delegate_tx(
        _rail(), await _user_id(who), body.method_id, "approve", await _budget_base()
    )


@router.post("/wallet/solana/approve/submit")
async def approve_submit(
    body: SignedTxIn, who: Principal = CurrentPrincipal, key: str = Depends(idempotency_key)
) -> dict:
    rail, user_id, budget = _rail(), await _user_id(who), await _budget_base()

    async def handler() -> dict:
        m = await methods.submit_delegate_tx(
            rail, user_id, body.method_id, body.challenge_id, body.transaction, budget
        )
        return _method_view(m, rail)

    return await idempotent(key, f"wallet-approve:{body.challenge_id}", body.model_dump(), handler)


@router.post("/wallet/solana/revoke/build")
async def revoke_build(body: MethodIn, who: Principal = CurrentPrincipal) -> dict:
    return await methods.build_delegate_tx(_rail(), await _user_id(who), body.method_id, "revoke", 0)


@router.post("/wallet/solana/revoke/submit")
async def revoke_submit(
    body: SignedTxIn, who: Principal = CurrentPrincipal, key: str = Depends(idempotency_key)
) -> dict:
    rail, user_id = _rail(), await _user_id(who)

    async def handler() -> dict:
        m = await methods.submit_revoke_tx(rail, user_id, body.method_id, body.challenge_id, body.transaction)
        return _method_view(m, rail)

    return await idempotent(key, f"wallet-revoke:{body.challenge_id}", body.model_dump(), handler)


@router.post("/wallet/solana/faucet")
async def faucet(who: Principal = CurrentPrincipal, key: str = Depends(idempotency_key)) -> dict:
    """Localnet only: test USDC for the managed wallet (on Devnet use faucet.circle.com)."""
    rail, user_id = _rail(), await _user_id(who)
    if not isinstance(rail.client, LocalnetClient):
        raise AppError(409, "faucet_devnet", "on Devnet, request test USDC at faucet.circle.com")
    async with db.session_scope() as s:
        m = await methods.active(s, user_id)
        if m is None or m.mode != "managed":
            raise AppError(409, "no_managed_wallet", "create the managed test wallet first")
        owner = m.sol_owner

    async def handler() -> dict:
        from solders.pubkey import Pubkey

        amount = to_base_units(rail.settings.solana_localnet_faucet_usdc)
        signature = await methods.local_faucet(rail, Pubkey.from_string(owner), amount)
        return {"usdc": fmt_usdc(amount), "signature": signature}

    return await idempotent(key, f"wallet-faucet:{user_id}", {}, handler)


@router.get("/payments/{payment_id}/chain", dependencies=[Operator])
async def payment_chain(payment_id: str) -> dict:
    """On-chain proof of a Solana payment: each transaction with its signature, slot and Explorer link."""
    ctx = get_context()
    async with db.session_scope() as s:
        p = await s.get(Payment, payment_id)
        if p is None:
            raise not_found("payment")
        if p.provider != "solana":
            return {"rail": "tbc", "transactions": []}
        txs = (
            await s.exec(
                select(SolanaTx).where(SolanaTx.order_id == payment_id).order_by(col(SolanaTx.created_at))
            )
        ).all()
        cart = await s.get(Cart, p.cart_id) if p.cart_id else None
    rail = ctx.solana
    st = (cart.body_json.get("settlement") if cart else None) or {}
    return {
        "rail": "solana",
        "cluster": st.get("cluster"),
        "simulated": rail is None or isinstance(rail.client, LocalnetClient),
        "asset": "USDC",
        "amount_usdc": st.get("amount"),
        "to": st.get("to"),
        "custodial_escrow": True,
        "transactions": [
            {
                "kind": t.kind,
                "status": t.status,
                "signature": t.signature,
                "slot": t.slot,
                "amount_usdc": fmt_usdc(t.amount_base),
                "refund_usdc": fmt_usdc(t.refund_base),
                "memo": t.memo,
                "error": t.error,
                "explorer": rail.explorer(t.signature) if rail and t.status == "confirmed" else None,
                "at": t.created_at.isoformat(),
            }
            for t in txs
        ],
    }


@router.get("/admin/solana/health", dependencies=[Operator])
async def solana_health() -> dict:
    ctx = get_context()
    _rail()
    check = await ops.health(ctx)
    async with db.session_scope() as s:
        state = await s.get(RailState, "solana")
    return check | {"halted": bool(state and state.halted), "halt_reason": state.reason if state else None}


@router.post("/admin/solana/halt")
async def solana_halt(body: HaltIn, who: Principal = CurrentPrincipal) -> dict:
    """The owner's per-rail switch; resuming is a widening, so it needs step-up."""
    _rail()
    if not body.halted:
        ensure_step_up(who)
    await ops.set_halt(body.halted, "owner" if body.halted else None)
    if not body.halted:
        await ops.health(get_context())
    async with db.session_scope() as s:
        await chain.append(s, "human", "rail.owner_switch", {"rail": "solana", "halted": body.halted})
    return {"halted": body.halted}
