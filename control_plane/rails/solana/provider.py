"""SolanaProvider (spec-solana §4.1, §4.2): USDC hold → verify → settle through the custodial escrow.

It answers in the TPay status words the Hold-to-Verify service already speaks:
held = WaitingConfirm · settled = Succeeded / PartialReturned · all returned = Returned · Failed ·
unknown outcome = pending_bank (looked up again, never re-sent blindly).

`payments.amount_minor` stays in GEL tetri (the owner's one budget); USDC base units live in the signed cart
`settlement` and in `solana_txs`. Status changes come only from on-chain balance deltas (`ledger`, `verify`).
"""

from __future__ import annotations

import logging
from dataclasses import dataclass

from solders.keypair import Keypair
from solders.pubkey import Pubkey
from sqlalchemy import text
from sqlmodel import col, select

from control_plane import db
from control_plane.models import Cart, Payment, PaymentMethod, RailState, SolanaTx, User
from control_plane.rails.solana import keys, ledger, verify
from control_plane.rails.solana import tx as txb
from control_plane.rails.solana.amounts import to_base_units
from control_plane.rails.solana.runtime import SolanaRail

log = logging.getLogger("solana.provider")


@dataclass(frozen=True)
class RailResult:
    status: str  # WaitingConfirm | Succeeded | PartialReturned | Returned | Failed | pending_bank
    signature: str | None = None
    reason: str | None = None  # stable code for the audit log / UI (E10, E13, E15…)


class RailHalted(Exception):
    pass


@dataclass(frozen=True)
class Spend:
    """Whose USDC a hold moves: the method's mode and token account, and the key that signs for it."""

    mode: str  # delegate | managed
    ata: str
    agent: str | None
    buyer: Pubkey
    authority: Keypair


async def is_halted(rail_name: str = "solana") -> bool:
    async with db.session_scope() as s:
        row = await s.get(RailState, rail_name)
        return bool(row and row.halted)


def settlement_of(cart: Cart) -> dict:
    st = cart.body_json.get("settlement")
    if not st:
        raise ValueError("cart has no Solana settlement")
    return st


class SolanaProvider:
    name = "solana"

    def __init__(self, rail: SolanaRail) -> None:
        self.rail = rail

    # ── hold ──────────────────────────────────────────────────────────────────────────────────────────
    async def hold(self, payment_id: str) -> RailResult:
        if await is_halted():
            return RailResult("Failed", reason="rail_halted")
        rail = self.rail
        async with db.session_scope() as s:
            p = await s.get(Payment, payment_id)
            assert p is not None
            assert p.cart_id is not None
            cart = await s.get(Cart, p.cart_id)
            assert cart is not None
            st = settlement_of(cart)
            run_user = (await s.exec(select(User).order_by(col(User.created_at)))).first()
            assert run_user is not None
            method = (
                await s.exec(
                    select(PaymentMethod).where(
                        PaymentMethod.user_id == run_user.id,
                        PaymentMethod.rail == "solana",
                        PaymentMethod.status == "active",
                    )
                )
            ).first()
            if method is None:
                return RailResult("Failed", reason="no_method")
            fee_payer = await keys.load(s, rail.vault, "fee_payer")
            escrow = await keys.ensure(s, rail.vault, "escrow")
            kind = "agent" if method.mode == "delegate" else "managed"
            authority = await keys.load(s, rail.vault, kind, run_user.id)
            amount = to_base_units(st["amount"])
            buyer = Pubkey.from_string(method.sol_owner)
            p.raw_last_json = {
                "rail": "solana",
                "usdc_base": amount,
                "buyer": method.sol_owner,
                "merchant": st["to"],
                "escrow": str(escrow),
                "method": method.id,
                "mode": method.mode,
            }
            spend = Spend(method.mode, method.sol_ata, method.agent_pubkey, buyer, authority)
        return await self.send_hold(payment_id, spend, fee_payer, escrow, amount)

    async def send_hold(
        self, order_id: str, spend: Spend, fee_payer, escrow: Pubkey, amount: int
    ) -> RailResult:
        """buyer → escrow for `order_id` (idempotent per order: a confirmed hold is never sent again)."""
        mint = self.rail.mint
        problem = await self._spendable(spend.ata, amount, spend.mode, spend.agent)
        if problem:
            return RailResult("Failed", reason=problem)
        memo = f"tzx:v1:hold:{order_id}"
        authority = spend.authority

        def make(blockhash, last_valid):
            ixs = txb.hold_instructions(
                fee_payer.pubkey(), spend.buyer, authority.pubkey(), escrow, mint, amount
            )
            signers = [fee_payer] if authority.pubkey() == fee_payer.pubkey() else [fee_payer, authority]
            return txb.build(fee_payer.pubkey(), ixs, blockhash, last_valid, memo), signers

        expect = verify.Expect(str(mint), memo, {spend.ata: -amount, str(txb.ata(escrow, mint)): amount})
        outcome = await ledger.run(self.rail.client, order_id, "hold", make, expect, amount=amount)
        return self._map(outcome, "WaitingConfirm")

    async def _spendable(self, ata_s: str, amount: int, mode: str, agent_s: str | None) -> str | None:
        """E10 (not enough USDC) and E15 (allowance revoked or too small) checked before building anything."""
        info = await self.rail.client.token_account(ata_s)
        if info is None or info.amount < amount:
            return "insufficient_usdc"
        if mode == "delegate" and (info.delegate != agent_s or info.delegated_amount < amount):
            return "delegate_revoked" if info.delegate != agent_s else "allowance_too_small"
        return None

    # ── settle / release ──────────────────────────────────────────────────────────────────────────────
    async def settle(self, payment_id: str, delivered: int) -> RailResult:
        """escrow → merchant (delivered) + escrow → buyer (rest) in ONE transaction; 0 = release."""
        async with db.session_scope() as s:
            p = await s.get(Payment, payment_id)
            assert p is not None
            assert p.raw_last_json
            info = dict(p.raw_last_json)
        return await self.send_settle(payment_id, info["merchant"], info["buyer"], delivered)

    async def send_settle(self, order_id: str, merchant_s: str, buyer_s: str, delivered: int) -> RailResult:
        """escrow → merchant (delivered) + escrow → buyer (the rest) for `order_id`; 0 = release."""
        payment_id = order_id
        rail, mint = self.rail, self.rail.mint
        async with db.session_scope() as s:
            held = await self.held_base(s, order_id)
            fee_payer = await keys.load(s, rail.vault, "fee_payer")
            escrow_kp = await keys.load(s, rail.vault, "escrow")
        if held is None:
            return RailResult("Failed", reason="no_confirmed_hold")
        if not 0 <= delivered <= held:
            raise ValueError("delivered must be between 0 and the held amount")
        refund = held - delivered
        assert delivered + refund == held  # invariant (spec §4.2): otherwise nothing is sent
        escrow, merchant, buyer = (
            escrow_kp.pubkey(),
            Pubkey.from_string(merchant_s),
            Pubkey.from_string(buyer_s),
        )
        kind = "refund" if delivered == 0 else "settle"
        memo = f"tzx:v1:{kind}:{payment_id}"

        def make(blockhash, last_valid):
            ixs = txb.settle_instructions(
                fee_payer.pubkey(), escrow, merchant, buyer, mint, delivered, refund
            )
            return txb.build(fee_payer.pubkey(), ixs, blockhash, last_valid, memo), [fee_payer, escrow_kp]

        deltas = {str(txb.ata(escrow, mint)): -held}
        if delivered:
            deltas[str(txb.ata(merchant, mint))] = delivered
        if refund:
            deltas[str(txb.ata(buyer, mint))] = refund
        outcome = await ledger.run(
            rail.client,
            payment_id,
            kind,
            make,
            verify.Expect(str(mint), memo, deltas),
            amount=delivered,
            refund=refund,
        )
        final = "Returned" if delivered == 0 else ("Succeeded" if refund == 0 else "PartialReturned")
        result = self._map(outcome, final)
        if result.status == "Failed":  # a failed settle leaves the money held: keep the hold status
            return RailResult("WaitingConfirm", outcome.signature, outcome.error or "settle_failed")
        return result

    @staticmethod
    async def held_base(s, payment_id: str) -> int | None:
        row = (
            await s.exec(
                select(SolanaTx).where(
                    SolanaTx.order_id == payment_id, SolanaTx.kind == "hold", SolanaTx.status == "confirmed"
                )
            )
        ).first()
        return row.amount_base if row else None

    @staticmethod
    def _map(outcome: ledger.Outcome, success: str) -> RailResult:
        if outcome.status == "confirmed":
            return RailResult(success, outcome.signature)
        if outcome.status == "unknown":
            return RailResult("pending_bank", outcome.signature, "rpc_unknown")
        if outcome.status == "mismatch":
            return RailResult("Failed", outcome.signature, "verify_mismatch")
        return RailResult("Failed", outcome.signature, _reason(outcome.error))

    # ── escrow invariant (spec §2.3) ──────────────────────────────────────────────────────────────────
    async def escrow_check(self) -> dict:
        async with db.session_scope() as s:
            escrow = await keys.pubkey(s, "escrow")
            # Every company's open holds (the escrow is shared): a SECURITY DEFINER sum, ADR-0020 §1.
            open_holds = (await s.execute(text("SELECT platform_open_holds_base()"))).scalar_one()
        balance = 0
        if escrow is not None:
            info = await self.rail.client.token_account(str(txb.ata(escrow, self.rail.mint)))
            balance = info.amount if info else 0
        return {"escrow_base": balance, "open_holds_base": int(open_holds), "ok": balance >= int(open_holds)}


def _reason(error: str | None) -> str:
    text = (error or "").lower()
    if "custom(1)" in text or "insufficient" in text:
        return "insufficient_usdc"
    if "custom(4)" in text or "owner" in text:
        return "delegate_revoked"
    if "blockhash" in text:
        return "blockhash_expired"
    return "chain_rejected"
