"""Send-and-verify with idempotency (spec-solana §4.4).

- (order_id, kind) has at most one live row; a confirmed row is reused, never re-sent.
- The signature is written to the DB before the transaction is sent.
- A row with an unknown outcome is looked up first; a new transaction is built only once the old blockhash
  can no longer land (block height > last_valid_block_height) — never two live transactions at once.
- Done means getTransaction shows the expected balance deltas and memo (`verify.check`), nothing less.
- No DB transaction is open while the cluster is called.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable
from dataclasses import dataclass

from solders.hash import Hash
from solders.keypair import Keypair
from sqlmodel import col, select

from control_plane import clock, db
from control_plane.models import SolanaTx
from control_plane.rails.solana import verify
from control_plane.rails.solana.client import RpcRejected, RpcUnavailable, SolanaClient
from control_plane.rails.solana.tx import Built

log = logging.getLogger("solana.ledger")
CONFIRM_POLL_S = 0.5
CONFIRM_TIMEOUT_S = 60.0
MAX_REBUILDS = 2


@dataclass(frozen=True)
class Outcome:
    status: str  # confirmed | failed | unknown | mismatch
    signature: str | None = None
    error: str | None = None
    slot: int | None = None


Make = Callable[[Hash, int], tuple[Built, list[Keypair]]]


async def _live(order_id: str, kind: str) -> SolanaTx | None:
    async with db.session_scope() as s:
        return (
            await s.exec(
                select(SolanaTx).where(
                    SolanaTx.order_id == order_id,
                    SolanaTx.kind == kind,
                    col(SolanaTx.status).not_in(("expired", "failed")),
                )
            )
        ).first()


async def _mark(signature: str, status: str, *, error: str | None = None, slot: int | None = None) -> None:
    async with db.session_scope() as s:
        row = (await s.exec(select(SolanaTx).where(SolanaTx.signature == signature))).one()
        row.status, row.error, row.updated_at = status, error, clock.now()
        if slot is not None:
            row.slot = slot


async def _verified(client: SolanaClient, signature: str, expect: verify.Expect) -> Outcome:
    result = await client.transaction(signature)
    try:
        verify.check(result, expect)
    except verify.VerifyFailed as exc:
        await _mark(signature, "failed", error=f"verify: {exc}")
        log.error("transaction %s landed but failed verification: %s", signature, exc)
        return Outcome("mismatch", signature, str(exc))
    assert result is not None
    await _mark(signature, "confirmed", slot=result.slot)
    return Outcome("confirmed", signature, slot=result.slot)


async def _settle_existing(client: SolanaClient, row: SolanaTx, expect: verify.Expect) -> Outcome | None:
    """Resolve a row whose outcome we do not know yet. None = it is expired: a new one may be built."""
    if row.status == "confirmed":
        return Outcome("confirmed", row.signature, slot=row.slot)
    found = await client.status(row.signature)
    if found is not None and found.err is None and found.confirmation in ("confirmed", "finalized"):
        return await _verified(client, row.signature, expect)
    if found is not None and found.err is not None:
        await _mark(row.signature, "failed", error=found.err)
        return Outcome("failed", row.signature, found.err)
    if found is None and await client.block_height() > row.last_valid_block_height:
        await _mark(row.signature, "expired")
        return None
    return Outcome("unknown", row.signature)


async def _record(order_id: str, kind: str, built: Built, amount: int, refund: int) -> str:
    signature = str(built.tx.signatures[0])
    async with db.session_scope() as s:
        s.add(
            SolanaTx(
                order_id=order_id,
                kind=kind,
                signature=signature,
                amount_base=amount,
                refund_base=refund,
                memo=built.memo,
                blockhash=built.blockhash,
                last_valid_block_height=built.last_valid_block_height,
                status="sent",
            )
        )
    return signature


async def _confirm(client: SolanaClient, signature: str, last_valid: int) -> str:
    """confirmed | failed:<err> | expired | unknown"""
    waited = 0.0
    while waited <= CONFIRM_TIMEOUT_S:
        try:
            found = await client.status(signature)
            if found is not None and found.err is not None:
                return f"failed:{found.err}"
            if found is not None and found.confirmation in ("confirmed", "finalized"):
                return "confirmed"
            if found is None and await client.block_height() > last_valid:
                return "expired"
        except RpcUnavailable:
            pass
        await asyncio.sleep(CONFIRM_POLL_S)
        waited += CONFIRM_POLL_S
    return "unknown"


async def run(
    client: SolanaClient,
    order_id: str,
    kind: str,
    make: Make,
    expect: verify.Expect,
    *,
    amount: int,
    refund: int = 0,
) -> Outcome:
    existing = await _live(order_id, kind)
    if existing is not None:
        settled = await _settle_existing(client, existing, expect)
        if settled is not None:
            return settled
    for _ in range(MAX_REBUILDS + 1):
        blockhash, last_valid = await client.latest_blockhash()
        built, signers = make(blockhash, last_valid)
        if signers:  # a wallet-signed transaction arrives already signed (co-signed by the caller)
            built.tx.sign(signers, blockhash)
        signature = await _record(order_id, kind, built, amount, refund)
        try:
            await client.send(built.tx)
        except RpcRejected as exc:
            if "blockhash" in exc.reason.lower():  # E12: rebuild with a fresh blockhash
                await _mark(signature, "expired", error=exc.reason)
                continue
            await _mark(signature, "failed", error=exc.reason)
            return Outcome("failed", signature, exc.reason)
        except RpcUnavailable as exc:
            return Outcome("unknown", signature, str(exc))  # looked up later; never re-sent blindly
        state = await _confirm(client, signature, last_valid)
        if state == "confirmed":
            return await _verified(client, signature, expect)
        if state == "expired":
            await _mark(signature, "expired")
            continue
        if state.startswith("failed:"):
            await _mark(signature, "failed", error=state[7:])
            return Outcome("failed", signature, state[7:])
        return Outcome("unknown", signature)
    return Outcome("failed", None, "blockhash kept expiring")
