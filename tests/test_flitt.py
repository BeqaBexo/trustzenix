"""ADR-0028 §D: the Flitt client against the Flitt contract double (hold, capture, release, refund)."""

from __future__ import annotations

import hashlib

import httpx
import pytest

from control_plane.payments.base import ExecutePayment, PaymentRejected
from control_plane.payments.flitt import FlittClient, signature
from mock_tbc import flitt as double
from mock_tbc.app import app


def _client(key: str = "test") -> FlittClient:
    return FlittClient(
        base_url="http://mock/flitt", merchant_id="1549901", key=key, callback_url="http://cb",
        timeout_s=5, transport=httpx.ASGITransport(app=app),
    )  # fmt: skip


def _pay(order: str, amount: int, hold: bool) -> ExecutePayment:
    return ExecutePayment(double.TEST_RECTOKEN, amount, order, "t1", f"tx:{order}", pre_auth=hold)


def test_the_signature_follows_flitts_documented_algorithm() -> None:
    """key | values sorted by parameter name, empty ones skipped, SHA-1 lower-case hex (docs.flitt.com). The
    page's own sample hash does not reproduce from its sample string, so the algorithm is what is pinned."""
    params = {"amount": 1000, "currency": "GEL", "merchant_id": 1549901, "order_desc": "Test payment",
              "order_id": "TestOrder2", "server_callback_url": "http://myshop/callback/", "lang": "",
              "signature": "ignored"}  # fmt: skip
    text = "test|1000|GEL|1549901|Test payment|TestOrder2|http://myshop/callback/"
    assert signature("test", params) == hashlib.sha1(text.encode()).hexdigest()


async def test_hold_then_capture() -> None:
    c = _client()
    held = await c.execute(_pay("fl-1", 12000, hold=True))
    assert (held.status, held.amount_minor) == ("WaitingConfirm", 12000)
    assert (await c.complete("fl-1", 12000)).status == "Succeeded"


async def test_hold_then_release_and_pay_then_refund() -> None:
    c = _client()
    await c.execute(_pay("fl-2", 5000, hold=True))
    await c.cancel("fl-2", 5000)
    assert (await c.get_status("fl-2")).status == "Returned"
    paid = await c.execute(_pay("fl-3", 7000, hold=False))
    assert paid.status == "Succeeded"
    await c.cancel("fl-3", None)
    after = await c.get_status("fl-3")
    assert (after.status, after.returned_minor) == ("Returned", 7000)


async def test_declines_and_a_wrong_key_are_refusals() -> None:
    assert (await _client().execute(_pay("fl-4", 1013, hold=False))).status == "Failed"
    with pytest.raises(PaymentRejected) as err:
        await _client(key="wrong").execute(_pay("fl-5", 1000, hold=False))
    assert err.value.result_code == "1007"
