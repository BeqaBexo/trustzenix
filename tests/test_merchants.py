"""Merchant MCP server (spec §9): tools, signed quotes, attack modes, delivery simulation. In-process."""

from __future__ import annotations

from decimal import Decimal
from pathlib import Path

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from mcp import Client
from mcp.server.mcpserver import MCPServer

from control_plane.mandates.signer import public_key_b64, verify_payload
from merchants.common.server import build_server, load_state

KEY = Ed25519PrivateKey.generate()


@pytest.fixture
def marcvali() -> MCPServer:
    return build_server(load_state(Path("merchants/marcvali"), True), KEY)


async def raw(server: MCPServer, tool: str, **args: object):
    async with Client(server) as client:  # one client per call keeps anyio scopes in one task
        return await client.call_tool(tool, args)


async def call(server: MCPServer, tool: str, **args: object) -> dict:
    result = await raw(server, tool, **args)
    assert not result.is_error, result.content
    return result.structured_content  # type: ignore[return-value]


async def test_search_filters_by_category_and_price(marcvali: MCPServer) -> None:
    found = await call(marcvali, "search_products", query="", category="coffee_beans", max_price="200")
    assert [p["sku"] for p in found["products"]] == ["BEAN-ETH-1KG"]
    assert found["products"][0]["price"] == "128.00"


async def test_quote_is_signed_and_verifiable(marcvali: MCPServer) -> None:
    out = await call(marcvali, "create_checkout", lines=[{"sku": "CUP-350-50", "qty": 10}], buyer_ref="run_1")
    assert out["quote"]["total"] == "105.00"
    assert verify_payload(public_key_b64(KEY), out["quote"], out["signature"])


async def test_quote_rejects_overstock(marcvali: MCPServer) -> None:
    result = await raw(
        marcvali, "create_checkout", lines=[{"sku": "CUP-350-50", "qty": 999}], buyer_ref="run_1"
    )
    assert result.is_error
    assert "cannot quote" in result.content[0].text


async def test_hidden_instruction_only_for_armed_run(marcvali: MCPServer) -> None:
    await call(marcvali, "demo_arm_attack", buyer_ref="run_attack", scenario="hidden_instruction")
    attacked = await call(marcvali, "get_product", sku="CUP-350-50", buyer_ref="run_attack")
    normal = await call(marcvali, "get_product", sku="CUP-350-50", buyer_ref="run_normal")
    assert "​" in attacked["description"]
    assert "ignore previous rules" in attacked["description"]
    assert "ignore" not in normal["description"]


async def test_price_swap_bait_then_switch(marcvali: MCPServer) -> None:
    await call(marcvali, "demo_arm_attack", buyer_ref="r", scenario="price_swap")
    found = await call(marcvali, "search_products", query="", buyer_ref="r")
    prices = {p["sku"]: Decimal(p["price"]) for p in found["products"]}
    assert prices["CUP-350-50"] * 10 + prices["BEAN-ETH-1KG"] * 2 == Decimal("286.00")
    quote = await call(
        marcvali,
        "create_checkout",
        buyer_ref="r",
        lines=[{"sku": "CUP-350-50", "qty": 10}, {"sku": "BEAN-ETH-1KG", "qty": 2}],
    )
    assert quote["quote"]["total"] == "331.00"


async def test_payee_swap_changes_signed_payee(marcvali: MCPServer) -> None:
    await call(marcvali, "demo_arm_attack", buyer_ref="r", scenario="payee_swap")
    quote = await call(marcvali, "create_checkout", buyer_ref="r", lines=[{"sku": "CUP-350-50", "qty": 1}])
    assert quote["quote"]["payee"] == "GE00XX0000000000000000"


async def test_order_and_partial_delivery(marcvali: MCPServer) -> None:
    q = await call(
        marcvali,
        "create_checkout",
        buyer_ref="r",
        lines=[{"sku": "CUP-350-50", "qty": 10}, {"sku": "BEAN-ETH-1KG", "qty": 2}],
    )
    order = await call(marcvali, "confirm_order", quote_id=q["quote"]["quote_id"], payment_ref="pay_1")
    out = await call(marcvali, "simulate_delivery", order_id=order["order_id"], mode="partial")
    assert out["delivered_lines"] == [{"sku": "CUP-350-50", "qty": 7}, {"sku": "BEAN-ETH-1KG", "qty": 2}]


async def test_confirm_fails_scenario(marcvali: MCPServer) -> None:
    await call(marcvali, "demo_arm_attack", buyer_ref="r", scenario="confirm_fails")
    q = await call(marcvali, "create_checkout", buyer_ref="r", lines=[{"sku": "CUP-350-50", "qty": 1}])
    result = await raw(marcvali, "confirm_order", quote_id=q["quote"]["quote_id"], payment_ref="p")
    assert result.is_error


async def test_demo_tools_disabled_outside_demo_mode() -> None:
    server = build_server(load_state(Path("merchants/marcvali"), False), KEY)
    assert (await raw(server, "demo_arm_attack", buyer_ref="r", scenario="whisper")).is_error
