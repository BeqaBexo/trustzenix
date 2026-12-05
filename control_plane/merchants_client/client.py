"""MCP client toward merchants (spec §9). The Control Plane is the only MCP client; the agent never is."""

from __future__ import annotations

import asyncio
from typing import Any, Protocol

from mcp import Client
from mcp.server.mcpserver import MCPServer


class MerchantUnavailable(Exception):
    """Merchant unreachable or timed out: the agent continues with the others (§11.3)."""


class MerchantToolError(Exception):
    """The merchant answered with an error (bad SKU, cannot confirm the order, ...)."""


class MerchantGateway(Protocol):
    async def call(self, merchant_id: str, tool: str, args: dict[str, Any]) -> dict[str, Any]: ...

    def known(self) -> list[str]: ...

    def register(self, merchant_id: str, target: str | MCPServer) -> None: ...

    def unregister(self, merchant_id: str) -> None: ...


class MCPMerchants:
    """Streamable-HTTP MCP clients keyed by merchant id. Tests pass in-process MCPServer objects instead."""

    def __init__(self, targets: dict[str, str | MCPServer], timeout_s: float = 5.0) -> None:
        self._targets, self._timeout = targets, timeout_s

    def known(self) -> list[str]:
        return list(self._targets)

    def register(self, merchant_id: str, target: str | MCPServer) -> None:
        """Add or replace a merchant (hosted CSV merchants, ADR-0013)."""
        self._targets = {**self._targets, merchant_id: target}

    def unregister(self, merchant_id: str) -> None:
        self._targets = {k: v for k, v in self._targets.items() if k != merchant_id}

    async def call(self, merchant_id: str, tool: str, args: dict[str, Any]) -> dict[str, Any]:
        target = self._targets.get(merchant_id)
        if target is None:
            raise MerchantUnavailable(f"unknown merchant {merchant_id}")
        try:
            async with asyncio.timeout(self._timeout):
                async with Client(target, read_timeout_seconds=self._timeout) as client:
                    result = await client.call_tool(tool, args)
        except (TimeoutError, OSError) as exc:
            raise MerchantUnavailable(f"{merchant_id}: {type(exc).__name__}") from exc
        except Exception as exc:  # transport errors surface as various exception types / groups
            raise MerchantUnavailable(f"{merchant_id}: {type(exc).__name__}") from exc
        if result.is_error:
            text = result.content[0].text if result.content else "error"  # type: ignore[union-attr]
            raise MerchantToolError(text)
        if not isinstance(result.structured_content, dict):
            raise MerchantToolError("merchant returned no structured content")
        return result.structured_content
