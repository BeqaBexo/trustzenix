"""The only way a source adapter reaches the network (ADR-0025): https to the provider's own hosts, no
redirects, a timeout and a response size cap; answers parsed with Decimal (never float). Secrets are never
logged."""

from __future__ import annotations

import json
import logging
from decimal import Decimal
from typing import Any

import httpx

from control_plane.sources.domain import SourceError

log = logging.getLogger("sources.http")
MAX_BYTES = 2_000_000
TIMEOUT_S = 10.0


class SafeHttp:
    def __init__(
        self,
        allowed_hosts: frozenset[str],
        transport: httpx.AsyncBaseTransport | None = None,
        timeout_s: float = TIMEOUT_S,
        max_bytes: int = MAX_BYTES,
    ) -> None:
        self.allowed_hosts = allowed_hosts
        self.transport = transport
        self.timeout_s = timeout_s
        self.max_bytes = max_bytes

    def _checked(self, url: str) -> httpx.URL:
        parsed = httpx.URL(url)
        if parsed.scheme != "https" or parsed.host not in self.allowed_hosts:
            raise SourceError("blocked_host", parsed.host or "?")
        return parsed

    async def request(self, method: str, url: str, **kw: Any) -> Any:
        """JSON body of a 2xx answer; every other outcome is a SourceError with a code."""
        target = self._checked(url)
        try:
            async with (
                httpx.AsyncClient(
                    transport=self.transport, timeout=self.timeout_s, follow_redirects=False, trust_env=False
                ) as client,
                client.stream(method, target, **kw) as response,
            ):
                _status(response.status_code, target.host)
                body = await _read(response, self.max_bytes)
        except httpx.TimeoutException as exc:
            raise SourceError("unavailable", "timeout") from exc
        except httpx.HTTPError as exc:
            raise SourceError("unavailable", type(exc).__name__) from exc
        try:
            return json.loads(body, parse_float=Decimal)
        except ValueError as exc:
            raise SourceError("bad_response", "not JSON") from exc


def _status(code: int, host: str) -> None:
    if 200 <= code < 300:
        return
    log.info("source %s answered %s", host, code)
    if code in (401, 403):
        raise SourceError("unauthorized")
    if code == 429:
        raise SourceError("rate_limited")
    if code >= 500:
        raise SourceError("unavailable", str(code))
    if 300 <= code < 400:
        raise SourceError("bad_response", "redirect refused")
    raise SourceError("bad_request", str(code))


async def _read(response: httpx.Response, limit: int) -> bytes:
    chunks: list[bytes] = []
    size = 0
    async for chunk in response.aiter_bytes():
        size += len(chunk)
        if size > limit:
            raise SourceError("bad_response", "answer too large")
        chunks.append(chunk)
    return b"".join(chunks)
