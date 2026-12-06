# ruff: noqa: F811 — the shared `catalogue` fixture is imported
"""Solana as a Guard rail (ADR-0030) on localnet: the real SPL Token / ATA / Memo programs run in-process.
0 = hold + settle to the payee · 110 = USDC held in escrow · reject → released back to the wallet ·
a settled payment cannot be refunded · balances only from the chain."""

from __future__ import annotations

from datetime import timedelta
from decimal import Decimal

import pytest
from solders.pubkey import Pubkey
from sqlmodel import select

from control_plane import clock, db, tenancy
from control_plane.guard import service as guard
from control_plane.guard import worker
from control_plane.journal import agent, agent_settings
from control_plane.models import PaymentMethod, PlatformSetting, Tenant, User
from control_plane.rails.solana import keys, methods, ops
from control_plane.rails.solana import tx as txb
from control_plane.rails.solana.amounts import to_base_units
from control_plane.seed import seed
from control_plane.sources import service as sources
from tests.harness import System, build_system
from tests.identity import demo_sign_in
from tests.journal.test_agent import _company
from tests.test_api import _client
from tests.test_story import _txs, catalogue  # noqa: F401

pytestmark = pytest.mark.db


@pytest.fixture
async def system(pg: None, migrated: str, tmp_path) -> System:  # type: ignore[no-untyped-def]
    sys_ = build_system(
        tmp_path,
        migrated,
        solana_enabled=True,
        solana_cluster="localnet",
        solana_max_order_usdc=Decimal("5000"),
        solana_localnet_faucet_usdc=Decimal("3000"),
    )
    await seed(sys_.ctx, sys_.enter_card)
    await ops.bootstrap(sys_.ctx)
    return sys_


async def _usdc(system: System, owner: str) -> int:
    rail = system.ctx.solana
    assert rail is not None
    info = await rail.client.token_account(str(txb.ata(Pubkey.from_string(owner), rail.mint)))
    return info.amount if info else 0


async def _on_solana(system: System, tid: str) -> str:
    """The company pays with Solana from a managed wallet (3 000 test USDC). Returns the wallet address."""
    with tenancy.use(None):
        async with db.session_scope() as s:
            user_id = (await s.exec(select(User).order_by(User.created_at.desc()))).first().id  # type: ignore[union-attr]
    with tenancy.use(tid):
        assert system.ctx.solana is not None
        method = await methods.link_managed(system.ctx.solana, user_id)
        async with db.session_scope() as s:
            tenant = await s.get(Tenant, tid)
            assert tenant is not None
            await agent_settings.save(s, tenant, {"payment_rail": "SOLANA"}, None)
    return method.sol_owner


async def test_the_story_pays_holds_and_releases_on_solana(system: System, catalogue: None) -> None:
    async with _client(system, auth=False) as c:
        await demo_sign_in(c)
        h, tid = await _company(c, "FASHION_DISCOUNT")
        wallet = await _on_solana(system, tid)
        before = await _usdc(system, wallet)
        r = await c.post("/story/start", headers=h | {"Idempotency-Key": "sol-story-1"})
        assert r.status_code == 200, r.text
        with tenancy.use(tid):
            await sources.collect(system.ctx)
            await agent.process_outbox()
            await worker.auto_buy(system.ctx)
        txs = await _txs(tid)
        assert {n: (t.status, t.rail) for n, t in txs.items()} == {
            1: (0, "solana"),
            2: (110, "solana"),
            3: (120, "solana"),
        }, {n: (t.status, t.reason, t.bank_status) for n, t in txs.items()}
        assert (txs[1].bank_status, txs[2].bank_status) == ("Succeeded", "WaitingConfirm")
        paid, held = txs[1].rail_json["usdc_base"], txs[2].rail_json["usdc_base"]
        assert paid == txs[1].offer_amount_minor * 10_000  # the offer's USD 1:1 in USDC, no rate guessed
        assert await _usdc(system, wallet) == before - paid - held
        with tenancy.use(None):
            async with db.session_scope() as s:
                payee = str(await keys.pubkey(s, "payee"))
        assert await _usdc(system, payee) == paid

        no = await c.post(
            f"/guard/transactions/{txs[2].id}/reject", headers=h | {"Idempotency-Key": "sol-no-1"}
        )
        assert no.json()["status"] == 313
        with tenancy.use(tid):
            await guard.release_holds(system.ctx)
        assert await _usdc(system, wallet) == before - paid  # the held USDC is back
        clock.freeze(clock.now() + timedelta(minutes=2))
        with tenancy.use(tid):
            await guard.retry_waiting(system.ctx)
        clock.freeze(None)
        after = await _txs(tid)
        assert (after[2].bank_status, after[3].status, after[3].bank_status) == ("Released", 0, "Succeeded")

        with tenancy.use(tid), pytest.raises(guard.GuardError) as refused:
            await guard.refund(system.ctx, after[1].id, None)
        assert (
            refused.value.code == "refund_refused"
        )  # a settled USDC payment is not refundable (ADR-0016 §7)
        assert (await _txs(tid))[1].bank_status == "Succeeded"


async def test_no_wallet_means_no_solana_purchase(system: System, catalogue: None) -> None:
    async with _client(system, auth=False) as c:
        await demo_sign_in(c)
        h, tid = await _company(c, "FASHION_DISCOUNT")
        with tenancy.use(tid):
            async with db.session_scope() as s:
                tenant = await s.get(Tenant, tid)
                assert tenant is not None
                await agent_settings.save(s, tenant, {"payment_rail": "SOLANA"}, None)
                assert (await s.exec(select(PaymentMethod))).all() == []
        await c.post("/story/start", headers=h | {"Idempotency-Key": "sol-story-2"})
        with tenancy.use(tid):
            await sources.collect(system.ctx)
            await agent.process_outbox()
            await worker.auto_buy(system.ctx)
        assert await _txs(tid) == {}  # no wallet: nothing is started, a person decides


async def test_a_bad_payee_setting_pays_nothing(system: System, catalogue: None) -> None:
    async with _client(system, auth=False) as c:
        await demo_sign_in(c)
        h, tid = await _company(c, "FASHION_DISCOUNT")
        wallet = await _on_solana(system, tid)
        before = await _usdc(system, wallet)
        with tenancy.use(None):
            async with db.session_scope() as s:
                s.add(PlatformSetting(key="payments.solana_payee", value="not-a-wallet", note="test"))
        await c.post("/story/start", headers=h | {"Idempotency-Key": "sol-story-3"})
        with tenancy.use(tid):
            await sources.collect(system.ctx)
            await agent.process_outbox()
            await worker.auto_buy(system.ctx)
        txs = await _txs(tid)
        assert txs[1].status == 313, (txs[1].status, txs[1].reason, txs[1].bank_status)
        assert await _usdc(system, wallet) == before
        assert to_base_units("1") == 1_000_000
