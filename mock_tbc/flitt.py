"""Flitt contract double (ADR-0028 §D), mounted under /flitt on the mock service.

Same paths, wrapper, signature and fields as docs.flitt.com: `{"request": {...}}` → `{"response": {...}}`,
SHA-1 signature checked with the merchant's key (error 1007 when wrong), amounts in minor units.
It accepts Flitt's published test merchant (1549901 / key "test") and one built-in test card token.
Scenarios as with the TBC double: X-Mock-Scenario `declined | timeout`, or an amount ending in 13 → declined.
Card binding: `/api/checkout/url/` with `required_rectoken: "Y"` opens a test checkout page; paying there
approves the order and issues a new card token (returned as `rectoken` by the status call, as Flitt does).
In-memory by design.
"""

from __future__ import annotations

import asyncio
import hashlib
import html
import json
import os
import secrets
from dataclasses import dataclass, field
from typing import Any

from fastapi import APIRouter, Form, Header, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse

MERCHANT = os.environ.get("MOCK_FLITT_MERCHANT_ID", "1549901")
KEY = os.environ.get("MOCK_FLITT_KEY", "test")
TEST_RECTOKEN, TEST_CARD = "flitt_test_rectoken_4417", "444455XXXXXX6666"
TIMEOUT_DELAY_S = float(os.environ.get("MOCK_TBC_TIMEOUT_DELAY_S", "15"))
PUBLIC_URL = os.environ.get("MOCK_TBC_PUBLIC_URL", "http://localhost:8100")
router = APIRouter(prefix="/flitt")


@dataclass
class Order:
    order_id: str
    amount: int
    preauth: bool
    status: str  # created | approved | declined
    captured: bool = False
    reversed_amount: int = 0
    merchant_data: str = ""
    card: str = TEST_CARD
    rectoken: str | None = None
    wants_token: bool = False
    response_url: str = ""


@dataclass
class State:
    orders: dict[str, Order] = field(default_factory=dict)
    tokens: dict[str, str] = field(default_factory=dict)  # card tokens issued at checkout → masked card


state = State()


def _sign(params: dict[str, Any]) -> str:
    values = [str(params[k]) for k in sorted(params) if k != "signature" and params[k] not in (None, "")]
    return hashlib.sha1("|".join([KEY, *values]).encode()).hexdigest()  # noqa: S324 — Flitt's contract


def _fail(code: int, message: str) -> dict[str, Any]:
    return {"response": {"response_status": "failure", "error_code": code, "error_message": message,
                         "request_id": os.urandom(6).hex()}}  # fmt: skip


async def _read(request: Request) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
    try:
        body = (await request.json())["request"]
    except (ValueError, KeyError, TypeError):
        return None, _fail(1000, "Invalid request")
    if str(body.get("merchant_id")) != MERCHANT:
        return None, _fail(1016, "Merchant not found")
    if body.get("signature") != _sign(body):
        return None, _fail(1007, "Invalid signature")
    return body, None


def _view(o: Order) -> dict[str, Any]:
    released = o.preauth and not o.captured and o.reversed_amount >= o.amount
    info = {"capture_status": "captured" if o.captured else None} if o.preauth else {}
    return {"response": {
        "response_status": "success", "order_id": o.order_id, "merchant_id": int(MERCHANT),
        "order_status": "reversed" if released else o.status,
        "amount": str(o.amount), "actual_amount": str(o.amount if o.captured or not o.preauth else 0),
        "reversal_amount": str(o.reversed_amount), "currency": "GEL", "masked_card": o.card,
        "preauth": "Y" if o.preauth else "N", "tran_type": "purchase",
        "additional_info": json.dumps(info), "merchant_data": o.merchant_data,
    } | ({"rectoken": o.rectoken} if o.rectoken else {})}  # fmt: skip


@router.post("/api/recurring/")
async def recurring(request: Request, x_mock_scenario: str | None = Header(default=None)) -> dict[str, Any]:
    body, error = await _read(request)
    if error or body is None:
        return error or {}
    if x_mock_scenario == "timeout":
        await asyncio.sleep(TIMEOUT_DELAY_S)
    token = str(body.get("rectoken") or "")
    if token != TEST_RECTOKEN and token not in state.tokens:
        return _fail(1041, "Invalid rectoken")
    order_id, amount = str(body["order_id"]), int(body["amount"])
    if order_id in state.orders:  # the same order id again: Flitt answers with the existing order
        return _view(state.orders[order_id])
    declined = x_mock_scenario == "declined" or amount % 100 == 13
    order = Order(order_id, amount, body.get("preauth") == "Y", "declined" if declined else "approved",
                  merchant_data=str(body.get("merchant_data") or ""),
                  card=state.tokens.get(token, TEST_CARD))  # fmt: skip
    state.orders[order_id] = order
    return _view(order)


def _order(body: dict[str, Any]) -> Order | None:
    return state.orders.get(str(body.get("order_id")))


@router.post("/api/status/order_id/")
async def status(request: Request) -> dict[str, Any]:
    body, error = await _read(request)
    if error or body is None:
        return error or {}
    order = _order(body)
    return _view(order) if order else _fail(1018, "Order not found")


@router.post("/api/capture/order_id/")
async def capture(request: Request) -> dict[str, Any]:
    body, error = await _read(request)
    if error or body is None:
        return error or {}
    order = _order(body)
    if order is None or not order.preauth or order.status != "approved" or order.reversed_amount:
        return _fail(1019, "Capture is not possible")
    order.captured = True
    return {
        "response": {"response_status": "success", "order_id": order.order_id, "capture_status": "captured"}
    }


@router.post("/api/reverse/order_id/")
async def reverse(request: Request) -> dict[str, Any]:
    body, error = await _read(request)
    if error or body is None:
        return error or {}
    order = _order(body)
    amount = int(body.get("amount") or 0)
    if order is None or order.status != "approved" or amount <= 0:
        return _fail(1020, "Reverse is not possible")
    if order.preauth and not order.captured and amount != order.amount:
        return _fail(1021, "Partial reverse is not allowed for pre-payment")
    if order.reversed_amount + amount > order.amount:
        return _fail(1022, "Amount exceeds the payment")
    order.reversed_amount += amount
    return {
        "response": {"response_status": "success", "order_id": order.order_id, "reverse_status": "approved"}
    }


# ── hosted checkout (card binding) ──────────────────────────────────────────────────────────────────
@router.post("/api/checkout/url/")
async def checkout_url(request: Request) -> dict[str, Any]:
    body, error = await _read(request)
    if error or body is None:
        return error or {}
    order_id = str(body.get("order_id") or "")
    if not order_id or order_id in state.orders:
        return _fail(1013, "Duplicate order_id for merchant")
    state.orders[order_id] = Order(
        order_id, int(body.get("amount") or 0), body.get("preauth") == "Y", "created",
        merchant_data=str(body.get("merchant_data") or ""), wants_token=body.get("required_rectoken") == "Y",
        response_url=str(body.get("response_url") or ""),
    )  # fmt: skip
    url = f"{PUBLIC_URL}/flitt/checkout/{order_id}"
    return {"response": {"response_status": "success", "checkout_url": url}}


_PAGE = """<!doctype html><html lang="en"><meta charset="utf-8">
<meta name="viewport" content="width=device-width">
<title>Flitt · Test checkout</title><body style="font-family:Inter,system-ui;background:#EEF2F7;margin:0;
display:grid;place-items:center;min-height:100vh"><form method="post" style="background:#fff;padding:28px;
border-radius:18px;box-shadow:0 10px 40px #0002;width:min(360px,90vw)"><div style="background:#FFF3CD;
padding:8px 12px;border-radius:8px;font-size:13px">Test environment · no real money moves</div>
<h2 style="margin:16px 0 4px">Flitt test checkout</h2><p style="color:#555;margin:0 0 16px">{desc}</p>
<p style="font-size:32px;margin:0 0 16px"><b>{amount} GEL</b></p>
<label>Card number<input name="card" value="4444 5555 6666 6666" style="display:block;width:100%;padding:12px;
margin:6px 0 16px;border:1px solid #ddd;border-radius:10px;box-sizing:border-box"></label>
<button style="width:100%;padding:14px;border:0;border-radius:12px;background:#1F4FD8;color:#fff;
font-size:16px;min-height:44px">Pay</button></form></body></html>"""


def _pending(order_id: str) -> Order:
    order = state.orders.get(order_id)
    if order is None or order.status != "created":
        raise HTTPException(404, "no such checkout")
    return order


@router.get("/checkout/{order_id}", response_class=HTMLResponse)
async def checkout_page(order_id: str) -> str:
    order = _pending(order_id)
    desc = "Card binding (amount held, released at once)" if order.wants_token else "Purchase"
    return _PAGE.format(desc=html.escape(desc), amount=f"{order.amount / 100:.2f}")


@router.post("/checkout/{order_id}")
async def checkout_pay(order_id: str, card: str = Form("4444 5555 6666 6666")) -> RedirectResponse:
    order = _pending(order_id)
    digits = "".join(ch for ch in card if ch.isdigit()) or "4444555566666666"
    order.card = f"{digits[:6]}XXXXXX{digits[-4:]}"
    order.status = "declined" if order.amount % 100 == 13 else "approved"
    if order.wants_token and order.status == "approved":
        order.rectoken = f"flitt_rt_{secrets.token_hex(12)}"
        state.tokens[order.rectoken] = order.card
    return RedirectResponse(order.response_url or "/", status_code=303)
