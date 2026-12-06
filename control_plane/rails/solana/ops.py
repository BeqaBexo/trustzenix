"""Rail lifecycle (spec-solana §2.3, §6.1): start-up checks, the escrow invariant, unknown-outcome look-ups.

A failed check halts the rail (`rail_state`), never the whole app: the card keeps working (ADR-0016 §8).
"""

from __future__ import annotations

import logging
from decimal import Decimal

from sqlmodel import select

from control_plane import clock, db
from control_plane.audit import chain
from control_plane.context import AppContext
from control_plane.models import Payment, RailState
from control_plane.rails.solana import guard, keys
from control_plane.rails.solana.client import RpcError
from control_plane.rails.solana.localnet import LocalnetClient

log = logging.getLogger("solana.ops")
LAMPORTS = 1_000_000_000


async def set_halt(halted: bool, reason: str | None, check: dict | None = None) -> None:
    async with db.session_scope() as s:
        row = await s.get(RailState, "solana") or RailState(rail="solana")
        changed = row.halted != halted
        row.halted, row.reason, row.updated_at = halted, reason, clock.now()
        if check is not None:
            row.last_check_json = check
        s.add(row)
        if changed:
            await chain.append(
                s, "system", "rail.halted" if halted else "rail.resumed", {"rail": "solana", "reason": reason}
            )


async def bootstrap(ctx: AppContext) -> None:
    rail = ctx.solana
    if rail is None:
        return
    async with db.session_scope() as s:
        fee_payer = await keys.ensure(s, rail.vault, "fee_payer")
        await keys.ensure(s, rail.vault, "escrow")
        await keys.ensure(s, rail.vault, "payee")  # the Guard's demo payee wallet (ADR-0030)
        faucet = (
            await keys.ensure(s, rail.vault, "faucet") if isinstance(rail.client, LocalnetClient) else None
        )
    try:
        if isinstance(rail.client, LocalnetClient) and faucet is not None:
            rail.client.ensure_mint(str(rail.mint), faucet)
            if await rail.client.sol_balance(str(fee_payer)) < 5 * LAMPORTS:
                rail.client.airdrop(fee_payer, 100 * LAMPORTS)
        await guard.assert_cluster(rail.client, str(rail.mint))
    except guard.ClusterRefused as exc:
        log.error("%s", exc)
        await set_halt(True, "cluster_refused")
        return
    except RpcError as exc:
        log.warning("Solana RPC not reachable at start-up: %s", exc)
        await set_halt(True, "rpc_unavailable")
        return
    await health(ctx)


async def health(ctx: AppContext) -> dict:
    """Escrow ≥ open holds and a funded fee payer; a violation halts new holds."""
    rail = ctx.solana
    assert rail is not None
    async with db.session_scope() as s:
        fee_payer = await keys.pubkey(s, "fee_payer")
        escrow = await keys.pubkey(s, "escrow")
        row = await s.get(RailState, "solana")
        manual = bool(row and row.halted and row.reason == "owner")
    try:
        check = await ctx.solana_provider().escrow_check()
        lamports = await rail.client.sol_balance(str(fee_payer)) if fee_payer else 0
    except RpcError as exc:
        log.warning("health check could not reach the cluster: %s", exc)
        return {"ok": False, "reason": "rpc_unavailable"}
    sol = Decimal(lamports) / LAMPORTS
    check |= {
        "cluster": rail.cluster,
        "fee_payer": str(fee_payer),
        "escrow": str(escrow),
        "fee_payer_sol": f"{sol:.4f}",
        "fee_payer_low": sol < rail.settings.solana_fee_payer_min_sol,
        "checked_at": clock.now().isoformat(),
    }
    if manual:
        await set_halt(True, "owner", check)
    elif not check["ok"]:
        await set_halt(True, "escrow_invariant", check)
    elif check["fee_payer_low"]:
        await set_halt(True, "fee_payer_low", check)
    else:
        await set_halt(False, None, check)
    return check


async def reconcile(ctx: AppContext) -> int:
    """Look up Solana payments whose outcome was unknown (E11); the ledger never sends twice."""
    if ctx.solana is None:
        return 0
    from control_plane.payments import service as payments

    async with db.session_scope() as s:
        pending = [
            (p.id, p.run_id)
            for p in (
                await s.exec(
                    select(Payment).where(Payment.provider == "solana", Payment.status == "pending_bank")
                )
            ).all()
        ]
    for payment_id, run_id in pending:
        try:
            await payments.apply_rail(ctx, payment_id, run_id, await ctx.solana_provider().hold(payment_id))
        except RpcError as exc:
            log.info("Solana payment %s still unknown: %s", payment_id, exc)
    return len(pending)  # the escrow health check runs once per pass, platform-wide (reconciler)
