"""Acceptance criterion 1 (spec §1): mandate → search → cart → approval → preAuth → delivery → completion."""

from __future__ import annotations

import time

import pytest
from sqlmodel import select

from control_plane import db
from control_plane.agent.runner import execute_run, start_run
from control_plane.approvals import service as approvals
from control_plane.audit import chain, receipt
from control_plane.mandates import service as mandates
from control_plane.models import Approval, Cart, Payment, Run
from control_plane.payments import service as payments
from control_plane.purchase import pay_after_approval
from control_plane.seed import seed
from tests.harness import System, build_system

pytestmark = pytest.mark.db


@pytest.fixture
async def system(pg: None, migrated: str, tmp_path) -> System:
    sys_ = build_system(tmp_path, migrated)
    result = await seed(sys_.ctx, sys_.enter_card)
    assert result["status"] == "active", result
    return sys_


async def _run(system: System, text: str = "შეუკვეთე 500 ჭიქა და 2 კგ ყავა, ორშაბათამდე") -> str:
    run_id = await start_run(system.ctx, text, lang="ka")
    await execute_run(system.ctx, run_id)
    return run_id


async def test_full_cycle_with_partial_delivery(system: System) -> None:
    started = time.monotonic()
    async with db.session_scope() as s:
        m = await mandates.active(s)
        assert m
        assert m.card_mask == "•••• 4417"
        assert m.rec_id_enc
    run_id = await _run(system)

    async with db.session_scope() as s:
        run = await s.get(Run, run_id)
        cart = (await s.exec(select(Cart).where(Cart.run_id == run_id))).one()
        approval = (await s.exec(select(Approval).where(Approval.run_id == run_id))).one()
        assert run
        assert run.status == "awaiting_approval"
        assert (cart.merchant_id, cart.total_minor) == ("merchant_kava", 34000)
        assert cart.binding_json["status"] == "bound"
        card = await approvals.card(s, approval)
        assert card["budget_after"] == "900.00"
        assert [c["id"] for c in card["why_approval"]] == ["amount_limits"]
        await approvals.approve(system.ctx, s, approval.id)

    assert (await pay_after_approval(system.ctx, cart.id))["status"] == "WaitingConfirm"
    async with db.session_scope() as s:
        p = (await s.exec(select(Payment).where(Payment.run_id == run_id))).one()
        assert (p.status, p.amount_minor, p.order_id is not None) == ("WaitingConfirm", 34000, True)
        assert p.mandate_id
        assert p.merchant_payment_id == cart.cart_hash[7:23]

    delivered = await system.ctx.merchants.call(
        "merchant_kava", "simulate_delivery", {"order_id": p.order_id, "mode": "partial"}
    )
    out = await payments.confirm_delivery(system.ctx, p.id, delivered["delivered_lines"], "photo-1")
    assert (out["verdict"], out["captured_minor"], out["returned_minor"]) == ("partial", 31120, 2880)

    async with db.session_scope() as s:
        assert (await s.get(Run, run_id)).status == "completed"  # type: ignore[union-attr]
        verify = await chain.verify(s)
        assert verify["valid"]
        assert verify["length"] > 15
        r = await receipt.build(s, run_id)
        assert (r["payment"]["held"], r["payment"]["captured"], r["payment"]["returned"]) == (
            "340.00",
            "311.20",
            "28.80",
        )
        assert r["mandate"]["source_text"].startswith("თვეში 900")
    assert time.monotonic() - started < 60


async def test_rejected_approval_cancels_and_spends_nothing(system: System) -> None:
    run_id = await _run(system)
    async with db.session_scope() as s:
        approval = (await s.exec(select(Approval).where(Approval.run_id == run_id))).one()
        await approvals.reject(s, approval.id, "too expensive")
    async with db.session_scope() as s:
        assert (await s.get(Run, run_id)).status == "cancelled"  # type: ignore[union-attr]
        assert (await s.exec(select(Payment).where(Payment.run_id == run_id))).first() is None


async def test_agent_dynamics_out_of_stock_changes_the_cart(system: System) -> None:
    """§4.4: same request, cup stock = 0 → a different cart (400 ml substitute)."""
    system.states["merchant_kava"].products["CUP-350-50"].stock = 0
    run_id = await _run(system)
    async with db.session_scope() as s:
        cart = (await s.exec(select(Cart).where(Cart.run_id == run_id))).one()
        assert [ln["sku"] for ln in cart.body_json["lines"]] == ["CUP-400-50", "BEAN-ETH-1KG"]


async def test_over_budget_is_denied(system: System) -> None:
    """With 560 spent, a second 340 order exceeds the monthly cap → deny, no approval."""
    first = await _run(system)
    async with db.session_scope() as s:
        approval = (await s.exec(select(Approval).where(Approval.run_id == first))).one()
        await approvals.approve(system.ctx, s, approval.id)
        cart_id = approval.cart_id
    await pay_after_approval(system.ctx, cart_id)  # 340 now held → budget 900/900
    second = await _run(system)
    async with db.session_scope() as s:
        run = await s.get(Run, second)
        assert run
        assert (run.status, run.blocked_reason) == ("blocked", "policy:amount_limits")


async def test_ask_owner_when_ambiguous(system: System) -> None:
    system.ctx.llm_factory = lambda _s: __import__("control_plane.agent.llm", fromlist=["x"]).ReplayLLM(
        "ask_owner"
    )
    run_id = await _run(system, "ჭიქები გვჭირდება")
    async with db.session_scope() as s:
        run = await s.get(Run, run_id)
        assert run
        assert run.status == "awaiting_owner"
        assert "350" in (run.agent_question or "")


@pytest.mark.parametrize(("scenario", "bank_status"), [("declined", "Failed"), ("expired", "Expired")])
async def test_bank_decline_spends_nothing_and_revokes_token(
    system: System, scenario: str, bank_status: str
) -> None:
    """E1/E2: no retry, token revoked, run payment_failed, budget untouched."""
    from control_plane.models import PaymentToken
    from control_plane.spend import spend_state

    run_id = await _run(system)
    async with db.session_scope() as s:
        approval = (await s.exec(select(Approval).where(Approval.run_id == run_id))).one()
        await approvals.approve(system.ctx, s, approval.id)
    result = await payments.pay_cart(system.ctx, run_id, approval.cart_id, scenario=scenario)
    assert result["status"] == bank_status
    async with db.session_scope() as s:
        run = await s.get(Run, run_id)
        token = (await s.exec(select(PaymentToken).where(PaymentToken.cart_id == approval.cart_id))).one()
        assert run
        assert (run.status, run.blocked_reason) == ("payment_failed", f"bank_{bank_status.lower()}")
        assert token.revoked_at is not None
        assert (await spend_state(s)).month_spent_minor == 56000


async def test_timeout_never_creates_a_second_payment(
    system: System, monkeypatch: pytest.MonkeyPatch
) -> None:
    """E6: status unknown → pending_bank; the callback later matches it via extra2; nothing is re-sent."""
    import mock_tbc.app as mock

    monkeypatch.setattr(mock, "TIMEOUT_DELAY_S", 5)
    run_id = await _run(system)
    async with db.session_scope() as s:
        approval = (await s.exec(select(Approval).where(Approval.run_id == run_id))).one()
        await approvals.approve(system.ctx, s, approval.id)
    assert (await payments.pay_cart(system.ctx, run_id, approval.cart_id, scenario="timeout"))[
        "status"
    ] == "pending_bank"
    bank_side = [p for p in mock.state.payments.values() if p.extra2 and p.extra2.startswith("cart:")]
    assert len(bank_side) == 1
    await payments.handle_callback(system.ctx, bank_side[0].pay_id)  # late callback
    async with db.session_scope() as s:
        p = (await s.exec(select(Payment).where(Payment.run_id == run_id))).one()
        assert (p.status, p.pay_id) == ("WaitingConfirm", bank_side[0].pay_id)
