"""TBC E-Commerce (TPay) client (spec §2.2). Works unchanged against MockTBC: PAYMENT_PROVIDER only
switches base URL and credentials, which proves the mock honours the real contract.

Rules: Bearer token cached 23 h and renewed once on 401; 10 s timeout; no blind retries on money calls —
a timeout raises PaymentUnknown and the caller must re-check before doing anything else.
"""

from __future__ import annotations

import asyncio
import json
import re
import time
from decimal import Decimal
from typing import Any

import httpx

from control_plane.money import to_major, to_minor
from control_plane.payments.base import (
    CreatePayment,
    ExecutePayment,
    PaymentRejected,
    PaymentStatus,
    PaymentUnknown,
)

TOKEN_TTL_S = 23 * 3600
_DEC = re.compile(r'"__dec__(-?\d+\.\d{2})"')


def wire_json(body: dict[str, Any]) -> bytes:
    """JSON with Decimal amounts written as plain numbers — no float conversion anywhere."""

    def mark(value: Any) -> Any:
        if isinstance(value, Decimal):
            return f"__dec__{value:.2f}"
        raise TypeError(type(value).__name__)

    return _DEC.sub(r"\1", json.dumps(body, default=mark, ensure_ascii=True)).encode()


def _minor(value: Any) -> int:
    return to_minor(Decimal(str(value))) if value is not None else 0


def parse_status(data: dict[str, Any]) -> PaymentStatus:
    card = data.get("recurringCard") or {}
    links = data.get("links") or []
    links = links if isinstance(links, list) else [links]
    approval = next((link.get("uri") for link in links if link.get("rel") == "approval_url"), None)
    return PaymentStatus(
        pay_id=data["payId"],
        status=data["status"],
        amount_minor=_minor(data.get("amount")),
        confirmed_minor=_minor(data.get("confirmedAmount")),
        returned_minor=_minor(data.get("returnedAmount")),
        rec_id=card.get("recId") or data.get("recId"),
        card_mask=card.get("cardMask"),
        extra=data.get("extra"),
        extra2=data.get("extra2"),
        approval_url=approval,
        raw=data,
    )


class TBCClient:
    def __init__(
        self,
        *,
        name: str,
        base_url: str,
        apikey: str,
        client_id: str,
        client_secret: str,
        callback_url: str,
        timeout_s: float = 10.0,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self.name = name
        self._http = httpx.AsyncClient(base_url=base_url, timeout=timeout_s, transport=transport)
        self._deadline_s = timeout_s
        self._apikey, self._client_id, self._client_secret = apikey, client_id, client_secret
        self._callback_url = callback_url
        self._token: str | None = None
        self._token_at = 0.0
        self._lock = asyncio.Lock()

    async def aclose(self) -> None:
        await self._http.aclose()

    async def _access_token(self, force: bool = False) -> str:
        async with self._lock:
            if force or self._token is None or time.monotonic() - self._token_at > TOKEN_TTL_S:
                resp = await self._send(
                    "POST",
                    "/v1/tpay/access-token",
                    auth=False,
                    data={"client_id": self._client_id, "client_secret": self._client_secret},
                )
                self._token, self._token_at = resp["access_token"], time.monotonic()
            return self._token

    async def _send(
        self,
        method: str,
        path: str,
        *,
        auth: bool = True,
        json_body: dict | None = None,
        data: dict | None = None,
        scenario: str | None = None,
    ) -> dict[str, Any]:
        headers = {"apikey": self._apikey}
        if auth:
            headers["Authorization"] = f"Bearer {await self._access_token()}"
        if scenario:
            headers["X-Mock-Scenario"] = scenario
        content = None
        if json_body is not None:
            headers["Content-Type"] = "application/json"
            content = wire_json(json_body)
        try:
            async with asyncio.timeout(self._deadline_s):  # total deadline, not just per socket operation
                resp = await self._http.request(method, path, headers=headers, content=content, data=data)
        except (TimeoutError, httpx.TimeoutException, httpx.TransportError) as exc:
            raise PaymentUnknown(f"{method} {path}: {type(exc).__name__}") from exc
        if resp.status_code == 401 and auth:
            self._token = None
            raise PaymentRejected(401, "Unauthorized", "token rejected")
        if resp.status_code >= 500:
            raise PaymentUnknown(f"{method} {path}: HTTP {resp.status_code}")
        body = json.loads(resp.content, parse_float=Decimal) if resp.content else {}
        if resp.status_code >= 400:
            raise PaymentRejected(
                resp.status_code, body.get("title", "error"), body.get("detail", ""), body.get("resultCode")
            )
        return body

    async def _authed(self, method: str, path: str, **kw: Any) -> dict[str, Any]:
        """One automatic token refresh on 401 — safe because a 401 means nothing was executed."""
        try:
            return await self._send(method, path, **kw)
        except PaymentRejected as exc:
            if exc.status != 401:
                raise
            await self._access_token(force=True)
            return await self._send(method, path, **kw)

    async def create_payment(self, req: CreatePayment, *, scenario: str | None = None) -> PaymentStatus:
        amount = to_major(req.amount_minor)
        body: dict[str, Any] = {
            "amount": {
                "currency": "GEL",
                "total": amount,
                "subtotal": amount,
                "tax": Decimal("0.00"),
                "shipping": Decimal("0.00"),
            },
            "returnurl": req.return_url,
            "callbackUrl": self._callback_url,
            "preAuth": req.pre_auth,
            "merchantPaymentId": req.merchant_payment_id,
            "extra": req.extra,
            "extra2": req.extra2,
            "language": req.language.upper(),
            "saveCard": req.save_card,
            "description": req.description[:30],
            "expirationMinutes": 12,
        }
        if req.save_card_to_date:
            body["saveCardToDate"] = req.save_card_to_date
        data = await self._authed("POST", "/v1/tpay/payments", json_body=body, scenario=scenario)
        return parse_status(data)

    async def execute(self, req: ExecutePayment, *, scenario: str | None = None) -> PaymentStatus:
        body = {
            "recId": req.rec_id,
            "money": {"amount": to_major(req.amount_minor), "currency": "GEL"},
            "preAuth": req.pre_auth,
            "initiator": "merchant",
            "merchantPaymentId": req.merchant_payment_id,
            "extra": req.extra,
            "extra2": req.extra2,
        }
        data = await self._authed("POST", "/v1/tpay/payments/execution", json_body=body, scenario=scenario)
        return parse_status(data)

    async def get_status(self, pay_id: str) -> PaymentStatus:
        return parse_status(await self._authed("GET", f"/v1/tpay/payments/{pay_id}"))

    async def complete(self, pay_id: str, amount_minor: int) -> PaymentStatus:
        await self._authed(
            "POST", f"/v1/tpay/payments/{pay_id}/completion", json_body={"amount": to_major(amount_minor)}
        )
        return await self.get_status(pay_id)

    async def cancel(self, pay_id: str, amount_minor: int | None) -> None:
        body = {} if amount_minor is None else {"amount": to_major(amount_minor)}
        await self._authed("POST", f"/v1/tpay/payments/{pay_id}/cancel", json_body=body)

    async def delete_card(self, rec_id: str) -> None:
        await self._authed("POST", f"/v1/tpay/payments/{rec_id}/delete")
