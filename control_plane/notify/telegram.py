"""Telegram Bot API over httpx (ADR-0012): four calls, signed inline buttons, no third-party bot library.

The bot token is part of every URL, so the httpx request logger is held at WARNING and errors never echo URLs.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import logging
from dataclasses import dataclass
from typing import Any, Literal

import httpx

logging.getLogger("httpx").setLevel(logging.WARNING)  # its INFO line would print the token-bearing URL

API_BASE = "https://api.telegram.org"
Kind = Literal["a", "r"]  # approve | reject
_MAC_BYTES = 12


class TelegramError(Exception):
    """Any failed or unknown Bot API outcome. Callers treat it as 'not delivered' (retry), never as done."""


@dataclass(frozen=True)
class Button:
    text: str
    callback_data: str


def _key(token: str) -> bytes:
    return hmac.new(b"trustzenix/telegram-callback/v1", token.encode(), hashlib.sha256).digest()


def _mac(token: str, body: str) -> str:
    digest = hmac.new(_key(token), body.encode(), hashlib.sha256).digest()[:_MAC_BYTES]
    return base64.urlsafe_b64encode(digest).decode().rstrip("=")


def sign_callback(token: str, kind: Kind, approval_id: str) -> str:
    body = f"{kind}|{approval_id}"
    data = f"{body}|{_mac(token, body)}"
    if len(data.encode()) > 64:  # Telegram's hard limit for callback_data
        raise ValueError("callback_data too long")
    return data


def verify_callback(token: str, data: str) -> tuple[Kind, str] | None:
    """(kind, approval_id) when the mac is ours, else None. Constant-time comparison."""
    parts = data.split("|")
    if len(parts) != 3 or parts[0] not in ("a", "r") or not token:
        return None
    kind, approval_id, mac = parts
    if not hmac.compare_digest(mac, _mac(token, f"{kind}|{approval_id}")):
        return None
    return kind, approval_id  # type: ignore[return-value]


class TelegramClient:
    def __init__(
        self, token: str, *, timeout_s: float = 10.0, transport: httpx.AsyncBaseTransport | None = None
    ) -> None:
        self._token = token
        self._timeout = timeout_s
        self._transport = transport

    async def _call(self, method: str, payload: dict[str, Any], *, read_timeout: float | None = None) -> Any:
        timeout = httpx.Timeout(self._timeout, read=read_timeout or self._timeout)
        try:
            async with httpx.AsyncClient(
                base_url=f"{API_BASE}/bot{self._token}/", timeout=timeout, transport=self._transport
            ) as client:
                response = await client.post(method, json=payload)
        except httpx.HTTPError as exc:  # message only: str(exc) may contain the URL
            raise TelegramError(f"{method}: {type(exc).__name__}") from None
        try:
            body = response.json()
        except ValueError:
            raise TelegramError(f"{method}: HTTP {response.status_code}, not JSON") from None
        if not body.get("ok"):
            raise TelegramError(f"{method}: {body.get('error_code')} {str(body.get('description'))[:120]}")
        return body["result"]

    async def send_message(
        self, chat_id: str, text: str, *, buttons: list[Button] | None = None, silent: bool = False
    ) -> int:
        payload: dict[str, Any] = {
            "chat_id": chat_id,
            "text": text[:4000],
            "disable_notification": silent,
            "link_preview_options": {"is_disabled": True},
        }
        if buttons:
            payload["reply_markup"] = _keyboard(buttons)
        result = await self._call("sendMessage", payload)
        return int(result["message_id"])

    async def edit_message(self, chat_id: str, message_id: int, text: str) -> None:
        """Replace the text and drop the buttons (a decided approval keeps no live controls)."""
        await self._call(
            "editMessageText",
            {
                "chat_id": chat_id,
                "message_id": message_id,
                "text": text[:4000],
                "reply_markup": {"inline_keyboard": []},
            },
        )

    async def answer_callback(self, callback_id: str, text: str) -> None:
        await self._call("answerCallbackQuery", {"callback_query_id": callback_id, "text": text[:190]})

    async def get_updates(self, offset: int, timeout_s: int) -> list[dict[str, Any]]:
        result = await self._call(
            "getUpdates",
            {"offset": offset, "timeout": timeout_s, "allowed_updates": ["message", "callback_query"]},
            read_timeout=timeout_s + 10,
        )
        return list(result)


def _keyboard(buttons: list[Button]) -> dict[str, Any]:
    return {"inline_keyboard": [[{"text": b.text, "callback_data": b.callback_data} for b in buttons]]}
