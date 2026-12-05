"""Flitt client (ADR-0028 §D), on Flitt's public API contract (docs.flitt.com):

- `POST /api/recurring/` charges a saved card (rectoken) host-to-host. `preauth: "Y"` holds the amount until
  it is captured.
- `POST /api/capture/order_id/` captures a hold.
- `POST /api/reverse/order_id/` releases a hold or refunds a payment.
- `POST /api/status/order_id/` asks for the order's state.
- Every request is `{"request": {...}}` with `signature` = SHA-1 (lower-case hex) of the payment key, then the
  non-empty parameters sorted by name, joined with `|`. Amounts are minor units (integers).

Answers are mapped to the TPay status words the Guard already speaks, so the Guard is rail-agnostic:
approved+held → WaitingConfirm · approved → Succeeded · reversed → Returned · declined → Failed ·
expired → Expired · created/processing → InProgress. Timeouts and 5xx raise PaymentUnknown (never assume).
"""

from __future__ import annotations

import asyncio
import hashlib
import json
from decimal import Decimal
from typing import Any

import httpx

from control_plane.payments.base import (
    CreatePayment,
    ExecutePayment,
    PaymentRejected,
    PaymentStatus,
    PaymentUnknown,
)

_STATUS = {"declined": "Failed", "expired": "Expired", "reversed": "Returned", "created": "Created",
           "processing": "InProgress"}  # fmt: skip


def signature(key: str, params: dict[str, Any]) -> str:
    """Flitt's request signature: key | values of the non-empty parameters in name order."""
    values = [str(params[k]) for k in sorted(params) if k != "signature" and params[k] not in (None, "")]
    return hashlib.sha1("|".join([key, *values]).encode()).hexdigest()  # noqa: S324 — Flitt's contract


def parse(data: dict[str, Any]) -> PaymentStatus:
    status = str(data.get("order_status") or "")
    held = status == "approved" and _captured(data) is False
    word = (
        "WaitingConfirm"
        if held
        else "Succeeded"
        if status == "approved"
        else _STATUS.get(status, "InProgress")
    )
    if status == "approved" and int(data.get("reversal_amount") or 0) > 0:
        word = (
            "Returned" if int(data["reversal_amount"]) >= int(data.get("amount") or 0) else "PartialReturned"
        )
    return PaymentStatus(
        pay_id=str(data.get("order_id") or ""),
        status=word,
        amount_minor=int(data.get("amount") or 0),
        confirmed_minor=int(data.get("actual_amount") or 0) if not held else 0,
        returned_minor=int(data.get("reversal_amount") or 0),
        rec_id=data.get("rectoken") or None,
        card_mask=data.get("masked_card") or None,
        extra=data.get("merchant_data") or None,
        raw={
            k: v for k, v in data.items() if k not in ("rectoken", "signature", "response_signature_string")
        },
    )


def _captured(data: dict[str, Any]) -> bool | None:
    """True / False for a pre-authorised order (capture_status in additional_info), None otherwise."""
    if data.get("preauth") == "Y" or data.get("tran_type") == "preauth":
        info = data.get("additional_info")
        if isinstance(info, str):
            try:
                info = json.loads(info)
            except ValueError:
                info = {}
        return (info or {}).get("capture_status") == "captured"
    return None


class FlittClient:
    def __init__(
        self,
        *,
        base_url: str,
        merchant_id: str,
        key: str,
        callback_url: str,
        timeout_s: float,
        name: str = "flitt",
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self.name = name
        self._merchant, self._key, self._callback = merchant_id, key, callback_url
        self._deadline_s = timeout_s
        self._http = httpx.AsyncClient(
            base_url=base_url, timeout=timeout_s, transport=transport, trust_env=False
        )

    async def aclose(self) -> None:
        await self._http.aclose()

    async def _call(self, path: str, params: dict[str, Any], scenario: str | None = None) -> dict[str, Any]:
        body = {k: v for k, v in (params | {"merchant_id": self._merchant}).items() if v not in (None, "")}
        body["signature"] = signature(self._key, body)
        headers = {"Content-Type": "application/json"}
        if scenario:
            headers["X-Mock-Scenario"] = scenario
        try:
            async with asyncio.timeout(self._deadline_s):
                resp = await self._http.post(path, content=json.dumps({"request": body}), headers=headers)
        except (TimeoutError, httpx.TimeoutException, httpx.TransportError) as exc:
            raise PaymentUnknown(f"POST {path}: {type(exc).__name__}") from exc
        if resp.status_code >= 500:
            raise PaymentUnknown(f"POST {path}: HTTP {resp.status_code}")
        try:
            data = json.loads(resp.content, parse_float=Decimal).get("response") or {}
        except (ValueError, AttributeError) as exc:
            raise PaymentUnknown(f"POST {path}: unreadable answer") from exc
        if resp.status_code >= 400 or data.get("response_status") == "failure":
            code = str(data.get("error_code") or resp.status_code)
            raise PaymentRejected(resp.status_code if resp.status_code >= 400 else 422, "flitt", str(
                data.get("error_message") or "refused"), code)  # fmt: skip
        return data

    async def create_payment(self, req: CreatePayment, *, scenario: str | None = None) -> PaymentStatus:
        """Hosted checkout; `required_rectoken` makes Flitt return a card token for later charges."""
        data = await self._call(
            "/api/checkout/url/",
            {
                "order_id": req.merchant_payment_id, "order_desc": req.description[:1024],
                "currency": "GEL", "amount": req.amount_minor, "response_url": req.return_url,
                "server_callback_url": self._callback, "preauth": "Y" if req.pre_auth else "N",
                "required_rectoken": "Y" if req.save_card else "N", "merchant_data": req.extra2,
                "lang": req.language.lower(),
            },
            scenario,
        )  # fmt: skip
        return PaymentStatus(
            pay_id=req.merchant_payment_id, status="Created", amount_minor=req.amount_minor,
            approval_url=data.get("checkout_url"),
        )  # fmt: skip

    async def execute(self, req: ExecutePayment, *, scenario: str | None = None) -> PaymentStatus:
        data = await self._call(
            "/api/recurring/",
            {
                "order_id": req.merchant_payment_id, "order_desc": req.extra2, "currency": "GEL",
                "amount": req.amount_minor, "rectoken": req.rec_id, "preauth": "Y" if req.pre_auth else "N",
                "merchant_data": req.extra2, "server_callback_url": self._callback,
            },
            scenario,
        )  # fmt: skip
        return parse(data | {"preauth": "Y" if req.pre_auth else "N"})

    async def get_status(self, pay_id: str) -> PaymentStatus:
        return parse(await self._call("/api/status/order_id/", {"order_id": pay_id}))

    async def complete(self, pay_id: str, amount_minor: int) -> PaymentStatus:
        await self._call(
            "/api/capture/order_id/", {"order_id": pay_id, "amount": amount_minor, "currency": "GEL"}
        )
        return await self.get_status(pay_id)

    async def cancel(self, pay_id: str, amount_minor: int | None) -> None:
        """A held amount is released; a paid one is refunded (the same Flitt call). The full amount by
        default; `reverse_id` makes a retry safe."""
        if amount_minor is None:
            amount_minor = (await self.get_status(pay_id)).amount_minor
        await self._call(
            "/api/reverse/order_id/",
            {"order_id": pay_id, "amount": amount_minor, "currency": "GEL", "reverse_id": f"rev-{pay_id}"},
        )

    async def delete_card(self, rec_id: str) -> None:
        """Flitt has no call to delete a token: we forget it on our side (the caller drops it)."""
        return None
