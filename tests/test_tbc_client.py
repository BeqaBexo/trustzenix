"""TBC client ⇄ MockTBC contract (spec §2.2, §6.5, §10.5, §10.6). In-process ASGI, no network."""

from __future__ import annotations

from collections.abc import AsyncIterator

import httpx
import pytest

import mock_tbc.app as mock
from control_plane.payments.base import CreatePayment, ExecutePayment, PaymentRejected, PaymentUnknown
from control_plane.payments.tbc import TBCClient, wire_json


@pytest.fixture
async def tbc() -> AsyncIterator[tuple[TBCClient, httpx.AsyncClient]]:
    mock.state.payments.clear()
    mock.state.cards.clear()
    transport = httpx.ASGITransport(app=mock.app)
    client = TBCClient(
        name="mock",
        base_url="http://mock",
        apikey=mock.APIKEY,
        client_id=mock.CLIENT_ID,
        client_secret=mock.CLIENT_SECRET,
        callback_url="",
        timeout_s=2,
        transport=transport,
    )
    browser = httpx.AsyncClient(transport=transport, base_url="http://mock")
    yield client, browser
    await client.aclose()
    await browser.aclose()


async def _bind_card(client: TBCClient, browser: httpx.AsyncClient) -> str:
    created = await client.create_payment(
        CreatePayment(
            amount_minor=10,
            merchant_payment_id="bind01",
            extra="mnd_7Q2K9",
            extra2="bind",
            description="Mandate activation",
            language="ka",
            save_card=True,
            save_card_to_date="1226",
            return_url="http://app/done",
        )
    )
    assert created.status == "Created"
    assert created.approval_url
    await browser.post(f"/checkout/{created.pay_id}", data={"card": "4417123456784417"})
    held = await client.get_status(created.pay_id)
    assert (held.status, held.card_mask) == ("WaitingConfirm", "441712******4417")
    await client.cancel(created.pay_id, None)  # 0.10 GEL hold released immediately
    assert (await client.get_status(created.pay_id)).status == "Returned"
    assert held.rec_id
    return held.rec_id


def _exec(rec_id: str, minor: int, mpid: str = "cart0001") -> ExecutePayment:
    return ExecutePayment(
        rec_id=rec_id, amount_minor=minor, merchant_payment_id=mpid, extra="mnd_7Q2K9", extra2="cart:" + mpid
    )


async def test_hold_to_verify_partial_completion(tbc) -> None:
    client, browser = tbc
    rec_id = await _bind_card(client, browser)
    held = await client.execute(_exec(rec_id, 34000))
    assert held.status == "WaitingConfirm"
    done = await client.complete(held.pay_id, 31120)
    assert (done.status, done.confirmed_minor, done.returned_minor) == ("Succeeded", 31120, 2880)


async def test_partial_cancel_on_preauth_is_rejected(tbc) -> None:
    client, browser = tbc
    held = await client.execute(_exec(await _bind_card(client, browser), 34000))
    with pytest.raises(PaymentRejected) as err:
        await client.cancel(held.pay_id, 1000)
    assert err.value.result_code == "PartialCancelNotAllowed"


async def test_completion_cannot_exceed_hold(tbc) -> None:
    client, browser = tbc
    held = await client.execute(_exec(await _bind_card(client, browser), 34000))
    with pytest.raises(PaymentRejected):
        await client.complete(held.pay_id, 34001)


@pytest.mark.parametrize(("minor", "status"), [(34013, "Failed"), (34014, "Expired")])
async def test_test_amounts_trigger_failures(tbc, minor: int, status: str) -> None:
    client, browser = tbc
    result = await client.execute(_exec(await _bind_card(client, browser), minor))
    assert result.status == status


async def test_refund_after_capture_partial_then_rest(tbc) -> None:
    client, browser = tbc
    held = await client.execute(_exec(await _bind_card(client, browser), 34000))
    await client.complete(held.pay_id, 34000)
    await client.cancel(held.pay_id, 1620)
    after = await client.get_status(held.pay_id)
    assert (after.status, after.returned_minor) == ("PartialReturned", 1620)
    with pytest.raises(PaymentRejected):  # second partial cancel the same day
        await client.cancel(held.pay_id, 100)


async def test_deleted_card_cannot_be_charged(tbc) -> None:
    client, browser = tbc
    rec_id = await _bind_card(client, browser)
    await client.delete_card(rec_id)
    with pytest.raises(PaymentRejected):
        await client.execute(_exec(rec_id, 1000))


async def test_timeout_is_unknown_not_failed(tbc, monkeypatch: pytest.MonkeyPatch) -> None:
    client, browser = tbc
    rec_id = await _bind_card(client, browser)
    monkeypatch.setattr(mock, "TIMEOUT_DELAY_S", 5)
    with pytest.raises(PaymentUnknown):
        await client.execute(_exec(rec_id, 1000), scenario="timeout")


async def test_bad_credentials_rejected() -> None:
    client = TBCClient(
        name="mock",
        base_url="http://mock",
        apikey="wrong",
        client_id="x",
        client_secret="y",
        callback_url="",
        transport=httpx.ASGITransport(app=mock.app),
    )
    with pytest.raises(PaymentRejected):
        await client.get_status("tpay_x")
    await client.aclose()


def test_wire_json_writes_decimals_as_numbers() -> None:
    from decimal import Decimal

    assert wire_json({"amount": Decimal("340.00"), "x": "a"}) == b'{"amount": 340.00, "x": "a"}'
