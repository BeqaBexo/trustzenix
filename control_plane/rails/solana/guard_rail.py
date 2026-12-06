"""Solana as a Guard rail (ADR-0030): the Guard's `PaymentProvider` contract on the custodial USDC escrow.

The Guard speaks card words; here they mean:
- `execute(pre_auth=True)`: a hold, buyer → escrow. The answer is `WaitingConfirm` (the 110 amount block).
- `execute(pre_auth=False)`: a hold, then a settle at once. The answer is `Succeeded` (paid within limits).
- `complete`: the hold is settled, escrow → payee (110 approved).
- `cancel`: an open hold is released, escrow → buyer. A settled payment cannot be given back: the escrow has
  already paid the payee (ADR-0016 §7), so the refund is refused.
- `get_status`: read only from the confirmed rows of `solana_txs`, never assumed.

The amount: the Guard's limits stay in the company's base currency (GEL). The chain is paid the offer's own
USD amount 1:1 in USDC; no rate is guessed, and an offer in another currency is refused. The rail's
per-order USDC cap applies. The payee is `platform_settings` `payments.solana_payee`, or the platform's
own demo payee wallet (a system key in the vault). An address from a merchant or a catalogue never becomes
a payee.
"""

from __future__ import annotations

from solders.pubkey import Pubkey
from sqlmodel import select

from control_plane import db
from control_plane.guard.models import PaymentTransaction
from control_plane.models import PaymentMethod, PlatformSetting, SolanaTx
from control_plane.payments.base import (
    HELD,
    CreatePayment,
    ExecutePayment,
    PaymentRejected,
    PaymentStatus,
    PaymentUnknown,
)
from control_plane.rails.solana import keys
from control_plane.rails.solana.amounts import to_base_units
from control_plane.rails.solana.provider import RailResult, SolanaProvider, Spend, is_halted
from control_plane.rails.solana.runtime import SolanaRail

PAYEE_SETTING = "payments.solana_payee"
USD_LIKE = frozenset({"USD", "USDC"})
CENTS_TO_BASE = 10_000  # 2-decimal offer minor units → 6-decimal USDC base units


def _refused(code: str, detail: str = "") -> PaymentRejected:
    return PaymentRejected(409, "solana rail refused", detail or code, code)


def usdc_base(tx: PaymentTransaction) -> int:
    """The offer's own USD amount as USDC base units (1:1). Any other currency is refused, never converted."""
    if tx.offer_currency.upper() not in USD_LIKE or tx.offer_amount_minor <= 0:
        raise _refused("currency_not_supported", f"offer in {tx.offer_currency}")
    return tx.offer_amount_minor * CENTS_TO_BASE


async def payee(s, rail: SolanaRail) -> str:
    row = await s.get(PlatformSetting, PAYEE_SETTING)
    if row is not None and row.value.strip():
        try:
            return str(Pubkey.from_string(row.value.strip()))
        except ValueError as exc:
            raise _refused("payee_invalid") from exc
    return str(await keys.ensure(s, rail.vault, "payee"))


class SolanaGuardRail:
    name = "solana"

    def __init__(self, rail: SolanaRail) -> None:
        self.rail = rail
        self.core = SolanaProvider(rail)

    async def execute(self, req: ExecutePayment, *, scenario: str | None = None) -> PaymentStatus:
        if await is_halted():
            raise _refused("rail_halted")
        order = req.merchant_payment_id
        async with db.session_scope() as s:
            tx = await s.get(PaymentTransaction, req.extra2.removeprefix("tx:"))
            method = await s.get(PaymentMethod, req.rec_id)
            if tx is None or method is None or method.rail != "solana" or method.status != "active":
                raise _refused("no_method")
            amount = usdc_base(tx)
            if amount > to_base_units(self.rail.settings.solana_max_order_usdc):
                raise _refused("above_rail_cap")
            to = await payee(s, self.rail)
            fee_payer = await keys.load(s, self.rail.vault, "fee_payer")
            escrow = await keys.ensure(s, self.rail.vault, "escrow")
            kind = "agent" if method.mode == "delegate" else "managed"
            authority = await keys.load(s, self.rail.vault, kind, method.user_id)
            buyer = Pubkey.from_string(method.sol_owner)
            spend = Spend(method.mode, method.sol_ata, method.agent_pubkey, buyer, authority)
            tx.rail_json = {"order": order, "usdc_base": amount, "buyer": method.sol_owner, "payee": to}
        held = await self.core.send_hold(order, spend, fee_payer, escrow, amount)
        self._check(held, req.amount_minor, order)
        if req.pre_auth:
            return PaymentStatus(order, HELD, req.amount_minor, raw={"signature": held.signature})
        return await self._settle(order, req.amount_minor)

    async def complete(self, pay_id: str, amount_minor: int) -> PaymentStatus:
        return await self._settle(pay_id, amount_minor)

    async def cancel(self, pay_id: str, amount_minor: int | None) -> None:
        state = await self._state(pay_id)
        if state in ("Succeeded", "Returned"):
            raise _refused("refund_not_supported" if state == "Succeeded" else "already_returned")
        if state != HELD:
            raise _refused("no_confirmed_hold")
        info = await self._info(pay_id)
        result = await self.core.send_settle(pay_id, info["payee"], info["buyer"], 0)
        if result.status != "Returned":
            self._check(result, amount_minor or 0, pay_id)
            raise PaymentUnknown(f"release of {pay_id} not confirmed")

    async def get_status(self, pay_id: str) -> PaymentStatus:
        info = await self._info(pay_id)
        return PaymentStatus(pay_id, await self._state(pay_id), 0, raw={"usdc_base": info.get("usdc_base")})

    async def create_payment(self, req: CreatePayment, *, scenario: str | None = None) -> PaymentStatus:
        raise _refused("not_a_card_rail")

    async def delete_card(self, rec_id: str) -> None:
        raise _refused("not_a_card_rail")

    # ── helpers ───────────────────────────────────────────────────────────────────────────────────────
    async def _settle(self, order: str, amount_minor: int) -> PaymentStatus:
        info = await self._info(order)
        result = await self.core.send_settle(order, info["payee"], info["buyer"], int(info["usdc_base"]))
        if result.status == "Succeeded":
            return PaymentStatus(
                order, "Succeeded", amount_minor, amount_minor, raw={"signature": result.signature}
            )
        self._check(result, amount_minor, order)
        # a failed settle leaves the money held (send_settle answers WaitingConfirm): the Guard asks again
        raise PaymentUnknown(f"settle of {order} not confirmed: {result.reason}")

    @staticmethod
    def _check(result: RailResult, amount_minor: int, order: str) -> None:
        if result.status == "pending_bank":
            raise PaymentUnknown(f"Solana outcome unknown for {order}")
        if result.status == "Failed":
            raise _refused(result.reason or "chain_rejected")

    @staticmethod
    async def _info(order: str) -> dict:
        async with db.session_scope() as s:
            row = (
                await s.exec(select(PaymentTransaction).where(PaymentTransaction.bank_pay_id == order))
            ).first()
            if row is None or not row.rail_json:
                row = (
                    await s.exec(
                        select(PaymentTransaction).where(
                            PaymentTransaction.rail_json["order"].astext == order  # type: ignore[index]
                        )
                    )
                ).first()
            if row is None or not row.rail_json:
                raise PaymentUnknown(f"no Solana record for {order}")
            return dict(row.rail_json)

    @staticmethod
    async def _state(order: str) -> str:
        """The order's state from confirmed chain rows only: settled, returned, held, or unknown."""
        async with db.session_scope() as s:
            rows = (await s.exec(select(SolanaTx).where(SolanaTx.order_id == order))).all()
        done = {r.kind for r in rows if r.status == "confirmed"}
        if "settle" in done:
            return "Succeeded"
        if "refund" in done:
            return "Returned"
        if "hold" in done:
            return HELD
        if any(r.status in ("built", "sent") for r in rows):
            raise PaymentUnknown(f"Solana outcome unknown for {order}")
        return "Failed"
