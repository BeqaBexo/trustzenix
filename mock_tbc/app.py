"""MockTBC — the TBC E-Commerce (TPay) contract (spec §2.2, §10.6), checked against developers.tbcbank.ge.

Same paths, fields, statuses and auth (Bearer + apikey). Failure scenarios are triggered like bank test
cards: amount ending .13 → Failed, .14 → Expired; or the X-Mock-Scenario header:
declined | expired | no_callback | duplicate_callback | timeout.
In-memory by design: it is a test double, not a bank.
"""

from __future__ import annotations

import asyncio
import base64
import html
import json
import logging
import os
import re
import secrets
import uuid
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from typing import Any

import httpx
from fastapi import Depends, FastAPI, Form, Header, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse

from mock_tbc.flitt import router as flitt_router
from mock_tbc.google import router as google_router

log = logging.getLogger("mock_tbc")

APIKEY = os.environ.get("MOCK_TBC_APIKEY", "mock-apikey")
CLIENT_ID = os.environ.get("MOCK_TBC_CLIENT_ID", "mock-client")
CLIENT_SECRET = os.environ.get("MOCK_TBC_CLIENT_SECRET", "mock-secret")
PUBLIC_URL = os.environ.get("MOCK_TBC_PUBLIC_URL", "http://localhost:8100")
TIMEOUT_DELAY_S = float(os.environ.get("MOCK_TBC_TIMEOUT_DELAY_S", "15"))
CALLBACK_DELAY_S = float(os.environ.get("MOCK_TBC_CALLBACK_DELAY_S", "0.2"))
FINAL = {"Succeeded", "Failed", "Expired", "WaitingConfirm", "Returned", "PartialReturned"}


@dataclass
class MockPayment:
    pay_id: str
    amount: Decimal
    currency: str
    pre_auth: bool
    merchant_payment_id: str | None
    extra: str | None
    extra2: str | None
    callback_url: str | None
    return_url: str | None
    save_card: bool
    initiator: str
    scenario: str | None
    status: str = "Created"
    confirmed: Decimal = Decimal("0")
    returned: Decimal = Decimal("0")
    rec_id: str | None = None
    card_mask: str | None = None
    partial_cancel_days: set[date] = field(default_factory=set)
    created: datetime = field(default_factory=lambda: datetime.now(UTC))


@dataclass
class CibaRequest:
    """A TBC ID CIBA backchannel request (Identity Assurance, polling mode only)."""

    auth_req_id: str
    client_id: str
    login_hint: dict[str, str]
    binding_message: str
    expires_at: datetime
    status: str = "pending"  # pending | approved | denied | redeemed
    created: datetime = field(default_factory=lambda: datetime.now(UTC))


@dataclass
class State:
    tokens: set[str] = field(default_factory=set)
    payments: dict[str, MockPayment] = field(default_factory=dict)
    cards: dict[str, str] = field(default_factory=dict)  # recId → cardMask
    callbacks_sent: list[dict[str, Any]] = field(default_factory=list)
    ciba: dict[str, CibaRequest] = field(default_factory=dict)  # auth_req_id → request


state = State()
# A built-in saved card every test merchant can charge (like a sandbox's test token): never cleared.
TEST_REC_ID, TEST_CARD_MASK = "rec_test_4417", "441712******4417"
app = FastAPI(title="MockTBC (TPay contract)", version="1.0")
app.include_router(google_router)  # simulated Google sign-in for the demo (ADR-0018)
app.include_router(flitt_router)  # the Flitt contract double (ADR-0028)


def problem(status: int, title: str, detail: str, result_code: str | None = None) -> JSONResponse:
    body: dict[str, Any] = {
        "type": "about:blank",
        "title": title,
        "status": status,
        "detail": detail,
        "systemCode": f"MOCK-{status}",
    }
    if result_code:
        body["resultCode"] = result_code
    return JSONResponse(body, status_code=status, media_type="application/problem+json")


class ProblemError(Exception):
    def __init__(self, status: int, title: str, detail: str, result_code: str | None = None) -> None:
        self.response = problem(status, title, detail, result_code)


@app.exception_handler(ProblemError)
async def _problem_handler(_request: Request, exc: ProblemError) -> JSONResponse:
    return exc.response


def require_apikey(apikey: str | None = Header(default=None)) -> None:
    if apikey != APIKEY:
        raise ProblemError(401, "Unauthorized", "invalid apikey")


def require_auth(
    apikey: str | None = Header(default=None), authorization: str | None = Header(default=None)
) -> None:
    require_apikey(apikey)
    token = (authorization or "").removeprefix("Bearer ").strip()
    if token not in state.tokens:
        raise ProblemError(401, "Unauthorized", "invalid or missing access token")


def money(value: Any, name: str = "amount") -> Decimal:
    if isinstance(value, bool) or not isinstance(value, int | float | str):
        raise ProblemError(400, "Bad Request", f"{name} must be a number", "InvalidAmount")
    amount = Decimal(str(value)).quantize(Decimal("0.01"))
    if amount <= 0:
        raise ProblemError(400, "Bad Request", f"{name} must be positive", "InvalidAmount")
    return amount


def number(d: Decimal) -> float:
    return float(d)  # wire format of TPay is a JSON number


def _cents(amount: Decimal) -> int:
    return int((amount * 100) % 100)


def view(p: MockPayment) -> dict[str, Any]:
    return {
        "payId": p.pay_id,
        "status": p.status,
        "currency": p.currency,
        "amount": number(p.amount),
        "confirmedAmount": number(p.confirmed),
        "returnedAmount": number(p.returned),
        "links": [{"uri": f"{PUBLIC_URL}/checkout/{p.pay_id}", "method": "REDIRECT", "rel": "approval_url"}],
        "transactionId": f"UFC{p.pay_id[-8:]}",
        "recurringCard": {"recId": p.rec_id, "cardMask": p.card_mask, "expiryDate": "1228"}
        if p.rec_id
        else None,
        "paymentMethod": 5,
        "RNN": p.pay_id[-12:],
        "extra": p.extra,
        "extra2": p.extra2,
        "preAuth": str(p.pre_auth).lower(),
        "initiator": p.initiator,
        "httpStatusCode": 200,
        "developerMessage": None,
        "userMessage": None,
        "resultCode": None,
    }


async def _post_callback(p: MockPayment, times: int) -> None:
    for _ in range(times):
        await asyncio.sleep(CALLBACK_DELAY_S)
        state.callbacks_sent.append({"PaymentId": p.pay_id, "url": p.callback_url})
        try:
            async with httpx.AsyncClient(timeout=5) as client:
                await client.post(p.callback_url or "", json={"PaymentId": p.pay_id})
        except httpx.HTTPError as exc:
            log.warning("callback to %s failed: %s", p.callback_url, exc)


def fire_callback(p: MockPayment) -> None:
    if not p.callback_url or p.scenario == "no_callback" or p.status not in FINAL:
        return
    asyncio.get_running_loop().create_task(_post_callback(p, 2 if p.scenario == "duplicate_callback" else 1))


def settle(p: MockPayment, card_mask: str) -> None:
    """Customer has paid (checkout page or saved card): apply test-amount scenarios."""
    cents = _cents(p.amount)
    if cents == 13 or p.scenario == "declined":
        p.status = "Failed"
        return
    if cents == 14 or p.scenario == "expired":
        p.status = "Expired"
        return
    p.card_mask = card_mask
    if p.save_card and p.rec_id is None:
        p.rec_id = "rec_" + secrets.token_hex(8)
        state.cards[p.rec_id] = card_mask
    p.status = "WaitingConfirm" if p.pre_auth else "Succeeded"
    if not p.pre_auth:
        p.confirmed = p.amount


@app.get("/healthz")
async def healthz() -> dict[str, Any]:
    return {"status": "ok", "service": "mock-tbc", "payments": len(state.payments)}


@app.post("/v1/tpay/access-token", dependencies=[Depends(require_apikey)])
async def access_token(client_id: str = Form(...), client_secret: str = Form(...)) -> dict[str, str]:
    if not (
        secrets.compare_digest(client_id, CLIENT_ID) and secrets.compare_digest(client_secret, CLIENT_SECRET)
    ):
        raise ProblemError(400, "Bad Request", "invalid client credentials", "InvalidClient")
    token = secrets.token_urlsafe(24)
    state.tokens.add(token)
    return {"access_token": token, "token_type": "Bearer", "expires_in": "86400"}


def _new_payment(
    body: dict[str, Any], scenario: str | None, *, amount: Decimal, currency: str, initiator: str = "client"
) -> MockPayment:
    for key, limit in (("extra", 25), ("extra2", 52), ("description", 30)):
        value = body.get(key)
        if value is not None and (len(str(value)) > limit or not str(value).isascii()):
            raise ProblemError(400, "Bad Request", f"{key}: max {limit} ANS characters", "InvalidField")
    p = MockPayment(
        pay_id="tpay_" + secrets.token_hex(10),
        amount=amount,
        currency=currency,
        pre_auth=bool(body.get("preAuth", False)),
        merchant_payment_id=body.get("merchantPaymentId"),
        extra=body.get("extra"),
        extra2=body.get("extra2"),
        callback_url=body.get("callbackUrl"),
        return_url=body.get("returnurl"),
        save_card=bool(body.get("saveCard", False)),
        initiator=initiator,
        scenario=scenario,
    )
    state.payments[p.pay_id] = p
    return p


async def _maybe_timeout(scenario: str | None) -> None:
    if scenario == "timeout":
        await asyncio.sleep(TIMEOUT_DELAY_S)  # the payment exists, but the client gives up waiting (E6)


@app.post("/v1/tpay/payments", dependencies=[Depends(require_auth)])
async def create_payment(
    request: Request, x_mock_scenario: str | None = Header(default=None)
) -> dict[str, Any]:
    body = await request.json()
    amount_obj = body.get("amount") or {}
    if not body.get("returnurl") or "currency" not in amount_obj:
        raise ProblemError(400, "Bad Request", "returnurl and amount.currency are required", "InvalidRequest")
    p = _new_payment(
        body, x_mock_scenario, amount=money(amount_obj.get("total")), currency=amount_obj["currency"]
    )
    await _maybe_timeout(x_mock_scenario)
    return {
        "payId": p.pay_id,
        "status": p.status,
        "currency": p.currency,
        "amount": number(p.amount),
        "links": view(p)["links"],
        "transactionId": view(p)["transactionId"],
        "recId": None,
        "preAuth": str(p.pre_auth).lower(),
        "httpStatusCode": 200,
        "developerMessage": None,
        "userMessage": None,
        "expirationMinutes": body.get("expirationMinutes", 12),
    }


@app.post("/v1/tpay/payments/execution", dependencies=[Depends(require_auth)])
async def execute_recurring(
    request: Request, x_mock_scenario: str | None = Header(default=None)
) -> dict[str, Any]:
    body = await request.json()
    rec_id, money_obj = body.get("recId"), body.get("money") or {}
    if rec_id != TEST_REC_ID and rec_id not in state.cards:
        raise ProblemError(400, "Bad Request", "unknown or deleted recId", "InvalidRecId")
    p = _new_payment(
        body,
        x_mock_scenario,
        amount=money(money_obj.get("amount")),
        currency=money_obj.get("currency", "GEL"),
        initiator=body.get("initiator", "client"),
    )
    p.rec_id = rec_id
    settle(p, state.cards.get(rec_id, TEST_CARD_MASK))
    fire_callback(p)
    await _maybe_timeout(x_mock_scenario)
    v = view(p)
    return {
        k: v[k]
        for k in (
            "payId",
            "status",
            "currency",
            "amount",
            "transactionId",
            "preAuth",
            "initiator",
            "recurringCard",
            "httpStatusCode",
            "developerMessage",
            "userMessage",
        )
    } | {"links": v["links"][0]}


def _get(pay_id: str) -> MockPayment:
    p = state.payments.get(pay_id)
    if p is None:
        raise ProblemError(404, "Not Found", f"payment {pay_id} not found", "PaymentNotFound")
    return p


@app.get("/v1/tpay/payments/{pay_id}", dependencies=[Depends(require_auth)])
async def get_payment(pay_id: str) -> dict[str, Any]:
    return view(_get(pay_id))


@app.post("/v1/tpay/payments/{pay_id}/completion", dependencies=[Depends(require_auth)])
async def complete(pay_id: str, request: Request) -> dict[str, Any]:
    p = _get(pay_id)
    amount = money((await request.json()).get("amount"))
    if p.status != "WaitingConfirm":
        raise ProblemError(
            400, "Bad Request", f"cannot complete a payment in status {p.status}", "InvalidStatus"
        )
    if amount > p.amount:
        raise ProblemError(400, "Bad Request", "amount exceeds the held amount", "AmountTooLarge")
    p.confirmed, p.returned, p.status = amount, p.amount - amount, "Succeeded"
    fire_callback(p)
    return {
        "status": p.status,
        "amount": number(p.amount),
        "confirmedAmount": number(p.confirmed),
        "httpStatusCode": 200,
        "developerMessage": None,
        "userMessage": None,
    }


@app.post("/v1/tpay/payments/{pay_id}/cancel", dependencies=[Depends(require_auth)])
async def cancel(pay_id: str, request: Request) -> dict[str, Any]:
    p = _get(pay_id)
    raw = await request.body()
    body = (await request.json()) if raw else {}
    amount = money(body["amount"]) if body.get("amount") is not None else None
    if p.status == "WaitingConfirm":
        if amount is not None and amount != p.amount:
            raise ProblemError(
                400,
                "Bad Request",
                "partial cancel of a preAuth is not allowed; use completion",
                "PartialCancelNotAllowed",
            )
        p.returned, p.status = p.amount, "Returned"
    elif p.status in {"Succeeded", "PartialReturned"}:
        refunded = p.returned - (p.amount - p.confirmed)  # returned = auto-released hold part + refunds
        refundable = p.confirmed - refunded
        amount = amount or refundable
        if amount > refundable:
            raise ProblemError(400, "Bad Request", "amount exceeds refundable amount", "AmountTooLarge")
        today = datetime.now(UTC).date()
        if amount < refundable and today in p.partial_cancel_days:
            raise ProblemError(
                400, "Bad Request", "partial cancel allowed once per day", "PartialCancelLimit"
            )
        if amount < refundable:
            p.partial_cancel_days.add(today)
        p.returned += amount
        p.status = "Returned" if amount == refundable else "PartialReturned"
    else:
        raise ProblemError(
            400, "Bad Request", f"cannot cancel a payment in status {p.status}", "InvalidStatus"
        )
    fire_callback(p)
    return {"httpStatusCode": 200, "developerMessage": None, "userMessage": None}


@app.post("/v1/tpay/payments/{rec_id}/delete", dependencies=[Depends(require_auth)])
async def delete_card(rec_id: str) -> dict[str, Any]:
    if state.cards.pop(rec_id, None) is None:
        raise ProblemError(400, "Bad Request", "unknown recId", "InvalidRecId")
    return {"httpStatusCode": 200, "developerMessage": None, "userMessage": None}


# ── Hosted checkout page (stands in for TBC's card page; card data never reaches the merchant) ─────────
_PAGE = """<!doctype html><html lang="en"><meta charset="utf-8">
<meta name="viewport" content="width=device-width">
<title>TBC E-Commerce · Test</title><body style="font-family:Inter,system-ui;background:#F4F2EE;margin:0;
display:grid;place-items:center;min-height:100vh"><form method="post" style="background:#fff;padding:28px;
border-radius:18px;box-shadow:0 10px 40px #0002;width:min(360px,90vw)"><div style="background:#FFF3CD;
padding:8px 12px;border-radius:8px;font-size:13px">Test environment · no real money moves</div>
<h2 style="margin:16px 0 4px">MockTBC checkout</h2><p style="color:#555;margin:0 0 16px">{desc}</p>
<p style="font-size:32px;margin:0 0 16px"><b>{amount} {currency}</b></p>
<label>Card number<input name="card" value="4417 1234 5678 4417" style="display:block;width:100%;padding:12px;
margin:6px 0 16px;border:1px solid #ddd;border-radius:10px;box-sizing:border-box"></label>
<button style="width:100%;padding:14px;border:0;border-radius:12px;background:#161618;color:#D9B66B;
font-size:16px;min-height:44px">Pay</button></form></body></html>"""


@app.get("/checkout/{pay_id}", response_class=HTMLResponse)
async def checkout_page(pay_id: str) -> str:
    p = _get(pay_id)
    desc = "Card binding (0.10 GEL hold, released immediately)" if p.save_card else "Purchase"
    return _PAGE.format(desc=html.escape(desc), amount=p.amount, currency=html.escape(p.currency))


@app.post("/checkout/{pay_id}")
async def checkout_pay(pay_id: str, card: str = Form("4417 1234 5678 4417")) -> RedirectResponse:
    p = _get(pay_id)
    if p.status != "Created":
        raise ProblemError(400, "Bad Request", "payment already processed", "InvalidStatus")
    digits = "".join(ch for ch in card if ch.isdigit()) or "4417"
    settle(p, f"{digits[:6]}******{digits[-4:]}")
    fire_callback(p)
    return RedirectResponse(p.return_url or "/", status_code=303)


# ── TBC ID CIBA (Identity Assurance) — the documented polling flow; the bank app is simulated ──
# POST /psd2/openbanking/oauth/bc-authorization → auth_req_id, expires_in, interval
# POST /openbanking/oauth/token (grant_type=urn:openid:params:grant-type:ciba) → tokens once approved.
# The pending/denied error codes are not documented by TBC; the mock uses RFC 6749 / CIBA Core names.
CIBA_GRANT = "urn:openid:params:grant-type:ciba"
CIBA_EXPIRES_S = 180
CIBA_INTERVAL_S = 2
_PNOGE = re.compile(r"^PNOGE-\d{11}$")
_MSISDN = re.compile(r"^\+995\d{9}$")


def _oauth_error(code: str, description: str, status: int = 400) -> JSONResponse:
    return JSONResponse({"error": code, "error_description": description}, status_code=status)


def _login_hint(raw: str) -> dict[str, str] | None:
    try:
        hint = json.loads(raw)
    except ValueError:
        return None
    if not isinstance(hint, dict) or len(hint) != 1:
        return None
    ((key, value),) = hint.items()
    ok = (key == "personal_number" and _PNOGE.match(str(value))) or (
        key == "msisdn" and _MSISDN.match(str(value))
    )
    return {key: str(value)} if ok else None


@app.post("/psd2/openbanking/oauth/bc-authorization", response_model=None)
async def ciba_authorize(
    client_id: str = Form(...),
    scope: str = Form(...),
    login_hint: str = Form(...),
    binding_message: str = Form(""),
    ui_locales: str = Form("ka"),
    x_mock_scenario: str | None = Header(default=None),
) -> JSONResponse | dict[str, Any]:
    if x_mock_scenario == "ciba_down":
        return problem(500, "Internal Server Error", "identity provider unavailable")
    if client_id != CLIENT_ID:
        return _oauth_error("invalid_client", "unknown client", 401)
    if "openid" not in scope.split():
        return _oauth_error("invalid_scope", "scope must include openid")
    hint = _login_hint(login_hint)
    if hint is None:
        return _oauth_error(
            "invalid_request", "login_hint: one of personal_number (PNOGE-…) or msisdn (+995…)"
        )
    req = CibaRequest(
        auth_req_id=str(uuid.uuid4()),
        client_id=client_id,
        login_hint=hint,
        binding_message=binding_message[:120],
        expires_at=datetime.now(UTC) + timedelta(seconds=CIBA_EXPIRES_S),
    )
    state.ciba[req.auth_req_id] = req
    return {"auth_req_id": req.auth_req_id, "expires_in": CIBA_EXPIRES_S, "interval": CIBA_INTERVAL_S}


def _b64(obj: dict[str, Any]) -> str:
    return base64.urlsafe_b64encode(json.dumps(obj, separators=(",", ":")).encode()).rstrip(b"=").decode()


def _id_token(req: CibaRequest) -> str:
    """Mock only: an unsigned token. A real integration verifies the bank's signature (JWKS)."""
    now = int(datetime.now(UTC).timestamp())
    claims = {
        "iss": "mock-tbc",
        "aud": req.client_id,
        "sub": next(iter(req.login_hint.values())),
        "iat": now,
        "exp": now + 300,
        "acr": "tbc-app-push",
        "auth_req_id": req.auth_req_id,
    }
    return f"{_b64({'alg': 'none', 'typ': 'JWT'})}.{_b64(claims)}."


@app.post("/openbanking/oauth/token", response_model=None)
async def ciba_token(
    grant_type: str = Form(...), client_id: str = Form(...), auth_req_id: str = Form(...)
) -> JSONResponse | dict[str, Any]:
    if grant_type != CIBA_GRANT:
        return _oauth_error("unsupported_grant_type", "only the CIBA grant is mocked here")
    req = state.ciba.get(auth_req_id)
    if req is None or req.client_id != client_id or req.status == "redeemed":
        return _oauth_error("invalid_grant", "unknown or already used auth_req_id")
    if req.status == "denied":
        return _oauth_error("access_denied", "the user rejected the request")
    if datetime.now(UTC) > req.expires_at:
        return _oauth_error("expired_token", "the request expired")
    if req.status == "pending":
        return _oauth_error("authorization_pending", "waiting for the user")
    req.status = "redeemed"  # a token is issued once
    return {
        "access_token": secrets.token_urlsafe(24),
        "token_type": "Bearer",
        "scope": "openid",
        "issued_at": str(int(datetime.now(UTC).timestamp() * 1000)),
        "expires_in": 3599,
        "id_token": _id_token(req),
    }


_APP = """<!doctype html><html lang="ka"><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>TBC app · simulated</title><style>
body{{font-family:system-ui;background:#0f1115;color:#f3f3f3;padding:20px;max-width:440px;margin:auto}}
.k{{color:#9aa0a6;font-size:12px}} h1{{font-size:20px;margin:4px 0 18px}}
form{{background:#1b1e24;border-radius:16px;padding:16px;margin-bottom:12px}}
.m{{margin:0 0 6px;font-size:15px}}
.r{{display:flex;gap:8px;margin-top:14px}}
button{{flex:1;min-height:44px;border:0;border-radius:12px;font-size:15px}}
.a{{background:#00a3e0;color:#fff}} .n{{background:#2a2e36;color:#f3f3f3}}</style>
<p class="k">SIMULATED BANK APP · MOCK</p><h1>დადასტურების მოთხოვნები</h1>{items}</html>"""
_ITEM = """<form method="post" action="/mock/ciba/{rid}/decide">
<p class="m">{msg}</p><p class="k">{who} · {left}s</p>
<div class="r"><button class="a" name="decision" value="approve">დადასტურება</button>
<button class="n" name="decision" value="reject">უარყოფა</button></div></form>"""


@app.get("/mock/ciba/app", response_class=HTMLResponse)
async def ciba_app() -> str:
    now = datetime.now(UTC)
    live = [r for r in state.ciba.values() if r.status == "pending" and r.expires_at > now]
    items = "".join(
        _ITEM.format(
            rid=html.escape(r.auth_req_id),
            msg=html.escape(r.binding_message or "Confirm"),
            who=html.escape(next(iter(r.login_hint.values()))),
            left=int((r.expires_at - now).total_seconds()),
        )
        for r in sorted(live, key=lambda r: r.created, reverse=True)
    )
    return _APP.format(items=items or '<p class="k">მოთხოვნები არ არის.</p>')


@app.post("/mock/ciba/{auth_req_id}/decide", response_model=None)
async def ciba_decide(auth_req_id: str, decision: str = Form(...)) -> RedirectResponse | JSONResponse:
    """The user taps approve or reject in the (simulated) bank app."""
    req = state.ciba.get(auth_req_id)
    if req is None or req.status != "pending" or datetime.now(UTC) > req.expires_at:
        return _oauth_error("invalid_request", "no such pending request", 404)
    req.status = "approved" if decision == "approve" else "denied"
    return RedirectResponse("/mock/ciba/app", status_code=303)


@app.post("/mock/reset")
async def reset() -> dict[str, str]:
    """Demo helper: forget all payments and cards (never exists on the real bank)."""
    state.payments.clear()
    state.cards.clear()
    state.callbacks_sent.clear()
    state.ciba.clear()
    return {"status": "reset"}
