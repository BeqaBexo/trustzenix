"""In-process test system: real PostgreSQL, real MCP merchant servers, real TBC client ⇄ MockTBC over ASGI,
replayed LLM. No network, no sockets except the database container.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlparse

import httpx
from cryptography.fernet import Fernet

import mock_tbc.app as mock
from control_plane.agent.llm import ReplayLLM
from control_plane.approvals.ciba import CibaClient
from control_plane.config import Settings
from control_plane.context import OWNER_KEY_ID, AppContext, set_context
from control_plane.mandates.signer import KeyStore
from control_plane.merchants_client.client import MCPMerchants
from control_plane.notify.notifier import Notifier
from control_plane.payments.tbc import TBCClient
from merchants.common.server import MerchantState, build_server, load_state

ROOT = Path(__file__).resolve().parents[1]


@dataclass
class System:
    ctx: AppContext
    states: dict[str, MerchantState]
    browser: httpx.AsyncClient

    async def enter_card(self, approval_url: str) -> None:
        await self.browser.post(urlparse(approval_url).path, data={"card": "4417 1234 5678 4417"})


def build_system(tmp: Path, database_url: str, **settings: object) -> System:
    mock.state.payments.clear()
    mock.state.cards.clear()
    keys = KeyStore(tmp / "keys")
    keys.generate(OWNER_KEY_ID)
    states = {
        mid: load_state(ROOT / "merchants" / folder, True)
        for mid, folder in (
            ("merchant_kava", "kava"),
            ("merchant_marcvali", "marcvali"),
            ("merchant_mshenebeli", "mshenebeli"),
        )
    }
    servers = {mid: build_server(st, keys.generate(mid)) for mid, st in states.items()}
    transport = httpx.ASGITransport(app=mock.app)
    cfg = Settings(
        _env_file=None,
        keys_dir=str(tmp / "keys"),
        database_url=database_url,
        llm_provider="replay",
        payment_provider="mock",
        **({"demo_sample_activity": False} | settings),
    )  # type: ignore[arg-type]
    payments = TBCClient(
        name="mock",
        base_url="http://mock",
        apikey=mock.APIKEY,
        client_id=mock.CLIENT_ID,
        client_secret=mock.CLIENT_SECRET,
        callback_url="",
        timeout_s=3,
        transport=transport,
    )
    ctx = AppContext(
        cfg,
        keys,
        MCPMerchants(servers, timeout_s=5),
        payments,
        ReplayLLM,  # type: ignore[arg-type]
        Fernet(Fernet.generate_key()),
        Notifier(cfg),
    )
    from control_plane.rails.solana.runtime import build_rail

    ctx.solana = build_rail(cfg)  # localnet in tests (ADR-0016), None unless solana_enabled
    from control_plane.payments.flitt import FlittClient
    from mock_tbc import flitt as flitt_double

    flitt_double.state.orders.clear()
    ctx.flitt = FlittClient(  # Flitt's public test merchant against the contract double (ADR-0028 §D)
        base_url="http://mock/flitt", merchant_id="1549901", key="test", callback_url="",
        timeout_s=3, name="flitt_mock", transport=transport,
    )  # fmt: skip
    ctx.ciba = CibaClient(base_url="http://mock", client_id=mock.CLIENT_ID, timeout_s=3, transport=transport)
    set_context(ctx)
    return System(ctx, states, httpx.AsyncClient(transport=transport, base_url="http://mock"))
