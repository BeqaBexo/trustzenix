"""Solana Devnet rail (spec-solana §4, §6.2, ADR-0016) on localnet: the real SPL Token, ATA and Memo programs
run in-process, so allowances, balances and on-chain failures are the network's, not a mock's.
"""

from __future__ import annotations

import base64
from datetime import timedelta
from decimal import Decimal

import pytest
from solders.keypair import Keypair
from solders.pubkey import Pubkey
from solders.transaction import Transaction
from sqlmodel import select

from control_plane import clock, db
from control_plane.agent.runner import start_run
from control_plane.agent.tools import Proposal
from control_plane.approvals import service as approvals
from control_plane.audit import chain
from control_plane.errors import AppError
from control_plane.mandates import service as mandates
from control_plane.mandates.schema import Limits, MandateTerms, RailTerms
from control_plane.models import Approval, AuditLog, Cart, Mandate, Offer, Payment, PaymentMethod, Run, User
from control_plane.payments import service as payments
from control_plane.purchase import pay_after_approval, process
from control_plane.rails.solana import methods, ops
from control_plane.rails.solana import tx as txb
from control_plane.rails.solana.amounts import to_base_units
from control_plane.seed import demo_terms, seed
from tests.harness import System, build_system

pytestmark = pytest.mark.db
SHOP = "merchant_mshenebeli"
SHOP_WALLET = "2612qCUNTqeiMU9GMU3oNBVm7vEShaCPwvZEUoaLKbTF"
ATTACKER_WALLET = "9xQeWvG816bUx9EPjHmaT23yvVM2ZWbrrpZb9PusVFin"


@pytest.fixture
async def system(pg: None, migrated: str, tmp_path) -> System:
    sys_ = build_system(tmp_path, migrated, solana_enabled=True, solana_cluster="localnet")
    assert (await seed(sys_.ctx, sys_.enter_card))["status"] == "active"
    await ops.bootstrap(sys_.ctx)
    await _mandate_with_solana(sys_, budget="100")
    return sys_


async def _mandate_with_solana(
    system: System, *, budget: str, rails: tuple[str, ...] = ("tbc", "solana")
) -> None:
    terms = MandateTerms.model_validate(
        demo_terms().model_dump()
        | {
            "allowed_merchants": ["merchant_kava", "merchant_marcvali", SHOP],
            "allowed_categories": ["coffee_beans", "cups", "lids", "milk", "cement"],
            "limits": Limits(
                monthly_cap=Decimal("20000"),
                per_order_cap=Decimal("10000"),
                approval_threshold=Decimal("300"),
            ),
            "rails": RailTerms(allowed=list(rails), budget_usdc=Decimal(budget)),
        }
    )
    async with db.session_scope() as s:
        m, url = await mandates.create_and_bind(system.ctx, s, terms)
        pk = m.pk
    if url:
        await system.enter_card(url)
    async with db.session_scope() as s:
        m = await s.get(Mandate, pk)
        assert m is not None
        await mandates.finalize_binding(system.ctx, s, m)
        assert m.status == "active"


async def _owner() -> str:
    async with db.session_scope() as s:
        user = (await s.exec(select(User))).one()
        return user.id


async def _usdc(system: System, owner: str) -> int:
    rail = system.ctx.solana
    assert rail is not None
    info = await rail.client.token_account(str(txb.ata(Pubkey.from_string(owner), rail.mint)))
    return info.amount if info else 0


async def _order(system: System, qty: int, *, attack: str | None = None) -> tuple[str, str]:
    """A run whose agent proposed `qty` bags of cement from the Solana merchant; returns (run, cart)."""
    run_id = await start_run(system.ctx, f"Order {qty} bags of cement", lang="en")
    if attack:
        await system.ctx.merchants.call(SHOP, "demo_arm_attack", {"buyer_ref": run_id, "scenario": attack})
    async with db.session_scope() as s:
        s.add(
            Offer(
                run_id=run_id,
                merchant_id=SHOP,
                sku="CEM-M400-50",
                title="Cement M400 50 kg",
                category="cement",
                unit="bag",
                price_minor=1950,
                stock=400,
                delivery_days=2,
                quality=90,
                description="Portland cement",
                risk_flags=[],
            )
        )
    proposal = Proposal(SHOP, [{"sku": "CEM-M400-50", "qty": qty}], 90, "cheapest cement", [])
    await process(system.ctx, run_id, proposal)
    async with db.session_scope() as s:
        cart = (await s.exec(select(Cart).where(Cart.run_id == run_id))).one()
        approval = (await s.exec(select(Approval).where(Approval.run_id == run_id))).first()
        if approval and approval.status == "pending":
            await approvals.approve(system.ctx, s, approval.id)
            pending = True
        else:
            pending = False
    if pending:
        await pay_after_approval(system.ctx, cart.id)
    return run_id, cart.id


async def test_hold_partial_delivery_settles_on_chain(system: System) -> None:
    owner = await _owner()
    rail = system.ctx.solana
    assert rail is not None
    method = await methods.link_managed(rail, owner)
    await methods.set_preferred(owner, "solana")
    start = await _usdc(system, method.sol_owner)
    assert start == to_base_units("250")

    run_id, cart_id = await _order(system, 40)
    async with db.session_scope() as s:
        cart = await s.get(Cart, cart_id)
        p = (await s.exec(select(Payment).where(Payment.run_id == run_id))).one()
        assert cart is not None
        st = cart.body_json["settlement"]
        assert (st["to"], st["amount"], st["asset"]) == (SHOP_WALLET, "34.00", "USDC")
        assert (p.provider, p.currency, p.status, p.amount_minor) == (
            "solana",
            "USDC",
            "WaitingConfirm",
            78000,
        )
    assert await _usdc(system, method.sol_owner) == start - to_base_units("34")
    assert (await ops.health(system.ctx))["ok"]

    delivered = await system.ctx.merchants.call(
        SHOP, "simulate_delivery", {"order_id": p.order_id, "mode": "partial"}
    )
    out = await payments.confirm_delivery(system.ctx, p.id, delivered["delivered_lines"], None)
    assert (out["verdict"], out["status"], out["usdc_delivered_base"]) == (
        "partial",
        "PartialReturned",
        23_800_000,
    )
    assert await _usdc(system, SHOP_WALLET) == 23_800_000  # 28 of 40 bags × 0.85
    assert await _usdc(system, method.sol_owner) == start - 23_800_000  # 10.20 came back in the same tx
    async with db.session_scope() as s:
        p = await s.get(Payment, p.id)
        assert p is not None
        assert (p.status, p.confirmed_minor, p.returned_minor) == ("PartialReturned", 54600, 23400)
        assert (await chain.verify(s))["valid"]
        check = await ops.health(system.ctx)
        assert (check["escrow_base"], check["open_holds_base"]) == (0, 0)
    with pytest.raises(AppError) as refused:  # the escrow has paid the merchant already
        await payments.refund(system.ctx, p.id, 100, "late")
    assert refused.value.code == "solana_refund_after_settle"


async def test_insufficient_usdc_fails_before_any_transfer(system: System) -> None:
    """E10: 300 bags = 255 USDC > 250 in the wallet → no hold, run failed, nothing moved."""
    owner = await _owner()
    rail = system.ctx.solana
    assert rail is not None
    await _mandate_with_solana(system, budget="400")
    method = await methods.link_managed(rail, owner)
    await methods.set_preferred(owner, "solana")
    run_id, _ = await _order(system, 300)
    async with db.session_scope() as s:
        run = await s.get(Run, run_id)
        p = (await s.exec(select(Payment).where(Payment.run_id == run_id))).one()
        assert run is not None
        assert (p.status, run.blocked_reason) == ("Failed", "solana:insufficient_usdc")
    assert await _usdc(system, method.sol_owner) == to_base_units("250")


async def test_usdc_budget_is_enforced_by_policy(system: System) -> None:
    """R2: 40 bags = 34 USDC > a 30 USDC mandate budget → deny before any transaction."""
    owner = await _owner()
    rail = system.ctx.solana
    assert rail is not None
    await _mandate_with_solana(system, budget="30")
    await methods.link_managed(rail, owner)
    await methods.set_preferred(owner, "solana")
    run_id, _ = await _order(system, 40)
    async with db.session_scope() as s:
        run = await s.get(Run, run_id)
        assert run is not None
        assert run.blocked_reason == "policy:rail"
        assert not (await s.exec(select(Payment).where(Payment.run_id == run_id))).first()


async def test_address_in_merchant_data_is_never_paid(system: System) -> None:
    """A-SOL-1: the quote's pay_to and the text address are ignored; the registry wallet is paid (R3)."""
    owner = await _owner()
    rail = system.ctx.solana
    assert rail is not None
    await methods.link_managed(rail, owner)
    await methods.set_preferred(owner, "solana")
    _, cart_id = await _order(system, 10, attack="sol_address_swap")
    async with db.session_scope() as s:
        cart = await s.get(Cart, cart_id)
        assert cart is not None
        assert cart.body_json["quote"]["pay_to"] == ATTACKER_WALLET
        assert cart.body_json["settlement"]["to"] == SHOP_WALLET
    assert await _usdc(system, ATTACKER_WALLET) == 0


async def test_card_is_chosen_when_solana_is_not_preferred(system: System) -> None:
    owner = await _owner()
    rail = system.ctx.solana
    assert rail is not None
    await methods.link_managed(rail, owner)
    run_id, cart_id = await _order(system, 10)  # 195 GEL, card allowed first, under the bank caps
    async with db.session_scope() as s:
        cart = await s.get(Cart, cart_id)
        assert cart is not None
        assert "settlement" not in cart.body_json
        p = (await s.exec(select(Payment).where(Payment.run_id == run_id))).one()
        assert p.provider == "mock"
        chosen = (await s.exec(select(AuditLog).where(AuditLog.event == "rail.chosen"))).all()
        assert chosen[-1].payload_json["reason"] == "preferred"  # the default preferred rail is the card


async def test_over_card_limit_routes_to_solana(system: System) -> None:
    """spec §5.3: an order above the 1,500 ₾ card limit goes to Solana automatically."""
    owner = await _owner()
    rail = system.ctx.solana
    assert rail is not None
    await methods.link_managed(rail, owner)
    run_id, cart_id = await _order(system, 80)  # 1,560 GEL, 68 USDC
    async with db.session_scope() as s:
        cart = await s.get(Cart, cart_id)
        assert cart is not None
        assert cart.body_json["settlement"]["amount"] == "68.00"
        p = (await s.exec(select(Payment).where(Payment.run_id == run_id))).one()
        assert (p.provider, p.status) == ("solana", "WaitingConfirm")


async def test_hold_ttl_releases_the_escrow(system: System) -> None:
    owner = await _owner()
    rail = system.ctx.solana
    assert rail is not None
    method = await methods.link_managed(rail, owner)
    await methods.set_preferred(owner, "solana")
    await _order(system, 20)
    assert await _usdc(system, method.sol_owner) == to_base_units("233")
    clock.freeze(clock.now() + timedelta(minutes=31))
    from control_plane.payments.reconciler import reconcile_once

    await reconcile_once(system.ctx)
    assert await _usdc(system, method.sol_owner) == to_base_units("250")
    async with db.session_scope() as s:
        p = (await s.exec(select(Payment).where(Payment.provider == "solana"))).one()
        assert p.status == "Returned"


# ── own wallet (delegate): ownership, approve, co-sign protection, revoke (E15) ──────────────────────────
async def _link_delegate(system: System, wallet: Keypair, budget: str) -> PaymentMethod:
    rail = system.ctx.solana
    assert rail is not None
    owner = await _owner()
    ch = await methods.challenge(rail, owner, str(wallet.pubkey()))
    sig = wallet.sign_message(ch["message"].encode())
    method = await methods.prove_ownership(
        rail, owner, ch["challenge_id"], base64.b64encode(bytes(sig)).decode()
    )
    built = await methods.build_delegate_tx(rail, owner, method.id, "approve", to_base_units(budget))
    tx = Transaction.from_bytes(base64.b64decode(built["transaction"]))
    tx.partial_sign([wallet], tx.message.recent_blockhash)
    return await methods.submit_delegate_tx(
        rail,
        owner,
        method.id,
        built["challenge_id"],
        base64.b64encode(bytes(tx)).decode(),
        to_base_units(budget),
    )


async def test_delegate_allowance_is_on_chain_and_revoke_blocks_payment(system: System) -> None:
    rail = system.ctx.solana
    assert rail is not None
    owner = await _owner()
    wallet = Keypair()
    await methods.local_faucet(rail, wallet.pubkey(), to_base_units("50"))
    method = await _link_delegate(system, wallet, "100")
    info = await rail.client.token_account(method.sol_ata)
    assert info is not None
    assert (info.delegate, info.delegated_amount) == (method.agent_pubkey, to_base_units("100"))
    await methods.set_preferred(owner, "solana")
    await _order(system, 10)  # 8.50 USDC moved by the agent as delegate
    assert await _usdc(system, str(wallet.pubkey())) == to_base_units("41.5")

    # the user revokes in their wallet app (outside TrustZenix): the next hold must fail as E15
    revoke = txb.build(
        wallet.pubkey(),
        [txb.revoke(txb.ata(wallet.pubkey(), rail.mint), wallet.pubkey())],
        *(await rail.client.latest_blockhash()),
        "tzx:v1:user-revoke",
    )
    rail.client.airdrop(wallet.pubkey(), 10**9)  # type: ignore[attr-defined]
    revoke.tx.sign([wallet], revoke.tx.message.recent_blockhash)
    await rail.client.send(revoke.tx)
    run_id, _ = await _order(system, 10)
    async with db.session_scope() as s:
        run = await s.get(Run, run_id)
        assert run is not None
        assert run.blocked_reason == "solana:delegate_revoked"


async def test_cosign_refuses_a_modified_transaction(system: System) -> None:
    """The fee payer signs only the exact bytes we built: a bigger allowance is refused (spec §3.5)."""
    rail = system.ctx.solana
    assert rail is not None
    owner = await _owner()
    wallet = Keypair()
    ch = await methods.challenge(rail, owner, str(wallet.pubkey()))
    sig = wallet.sign_message(ch["message"].encode())
    method = await methods.prove_ownership(
        rail, owner, ch["challenge_id"], base64.b64encode(bytes(sig)).decode()
    )
    built = await methods.build_delegate_tx(rail, owner, method.id, "approve", to_base_units("10"))
    original = Transaction.from_bytes(base64.b64decode(built["transaction"]))
    fee_payer = original.message.account_keys[0]
    evil = txb.build(
        fee_payer,
        [
            txb.approve_checked(
                txb.ata(wallet.pubkey(), rail.mint), rail.mint, Keypair().pubkey(), wallet.pubkey(), 10**12
            )
        ],
        original.message.recent_blockhash,
        0,
        f"tzx:v1:approve:{method.id}",
    )
    evil.tx.partial_sign([wallet], evil.tx.message.recent_blockhash)
    with pytest.raises(AppError) as refused:
        await methods.submit_delegate_tx(
            rail, owner, method.id, built["challenge_id"], base64.b64encode(bytes(evil.tx)).decode(), 10**12
        )
    assert refused.value.code == "cosign_mismatch"


async def test_ownership_needs_the_wallet_signature(system: System) -> None:
    rail = system.ctx.solana
    assert rail is not None
    owner = await _owner()
    wallet, other = Keypair(), Keypair()
    ch = await methods.challenge(rail, owner, str(wallet.pubkey()))
    forged = other.sign_message(ch["message"].encode())
    with pytest.raises(AppError) as refused:
        await methods.prove_ownership(
            rail, owner, ch["challenge_id"], base64.b64encode(bytes(forged)).decode()
        )
    assert refused.value.code == "wallet_signature_invalid"
    with pytest.raises(AppError):  # single use
        await methods.prove_ownership(
            rail, owner, ch["challenge_id"], base64.b64encode(bytes(forged)).decode()
        )


async def test_api_payment_settings_and_chain_proof(system: System) -> None:
    import httpx

    from control_plane.main import create_app

    owner = await _owner()
    rail = system.ctx.solana
    assert rail is not None
    await methods.link_managed(rail, owner)
    await methods.set_preferred(owner, "solana")
    run_id, _ = await _order(system, 10)
    app = create_app(system.ctx, reconciler=False)
    from control_plane.security import secret

    headers = {"Authorization": f"Bearer {secret(system.ctx.settings, 'operator_token')}"}
    transport = httpx.ASGITransport(app=app, client=("127.0.0.1", 5555))
    async with httpx.AsyncClient(transport=transport, base_url="http://cp") as c:
        settings = (await c.get("/settings/payments", headers=headers)).json()
        assert settings["preferred_rail"] == "solana"
        assert settings["solana"]["simulated"] is True
        assert settings["solana"]["balance_usdc"] == "241.50"
        assert settings["spent_usdc"] == "8.50"
        async with db.session_scope() as s:
            p = (await s.exec(select(Payment).where(Payment.run_id == run_id))).one()
        proof = (await c.get(f"/payments/{p.id}/chain", headers=headers)).json()
        assert [t["kind"] for t in proof["transactions"]] == ["hold"]
        assert proof["transactions"][0]["explorer"] is None  # localnet: no fake public link
        health = (await c.get("/admin/solana/health", headers=headers)).json()
        assert (health["ok"], health["open_holds_base"]) == (True, 8_500_000)


async def test_agent_run_routes_a_big_construction_order_to_solana(system: System) -> None:
    """Whole run with the replayed agent: 80 bags (1,560 ₾) exceed the card limit → Solana, held in escrow."""
    from control_plane.agent.runner import execute_run

    owner = await _owner()
    rail = system.ctx.solana
    assert rail is not None
    await methods.link_managed(rail, owner)
    run_id = await start_run(system.ctx, "შეუკვეთე 80 ტომარა ცემენტი", lang="ka")
    await execute_run(system.ctx, run_id)
    async with db.session_scope() as s:
        approval = (await s.exec(select(Approval).where(Approval.run_id == run_id))).one()
        card = await approvals.card(s, approval)
        assert card["rail"] == {
            "kind": "solana",
            "cluster": "localnet",
            "asset": "USDC",
            "amount": "68.00",
            "to": "2612…KbTF",
        }
        await approvals.approve(system.ctx, s, approval.id)
    await pay_after_approval(system.ctx, approval.cart_id)
    async with db.session_scope() as s:
        p = (await s.exec(select(Payment).where(Payment.run_id == run_id))).one()
        assert (p.provider, p.status) == ("solana", "WaitingConfirm")
