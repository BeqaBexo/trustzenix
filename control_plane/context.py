"""Composition root: every external dependency lives here so tests can swap any of them."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from cryptography.fernet import Fernet

from control_plane.agent.llm import LLM, AnthropicLLM, ReplayLLM, SpendMeter
from control_plane.config import Settings
from control_plane.mandates.signer import KeyStore
from control_plane.merchants_client.client import MCPMerchants, MerchantGateway
from control_plane.payments.base import PaymentProvider
from control_plane.payments.tbc import TBCClient

if TYPE_CHECKING:
    from control_plane.approvals.ciba import CibaClient
    from control_plane.notify.notifier import Notifier
    from control_plane.rails.solana.provider import SolanaProvider
    from control_plane.rails.solana.runtime import SolanaRail

OWNER_KEY_ID = "nino-key-1"


@dataclass
class AppContext:
    settings: Settings
    keys: KeyStore
    merchants: MerchantGateway
    payments: PaymentProvider
    llm_factory: Callable[[str], LLM]  # scenario → LLM (scenario only matters for replay)
    crypto: Fernet
    notifier: Notifier | None = None
    background: set = field(default_factory=set)  # strong refs to running tasks
    hosted_merchants: set[str] = field(default_factory=set)  # CSV merchants served in-process (ADR-0013)
    solana: SolanaRail | None = None  # Solana Devnet rail (ADR-0016); None = disabled
    ciba: CibaClient | None = None  # TBC ID CIBA approval channel (ADR-0017); None = disabled

    def solana_provider(self) -> SolanaProvider:
        from control_plane.rails.solana.provider import SolanaProvider

        if self.solana is None:
            raise RuntimeError("the Solana rail is disabled")
        return SolanaProvider(self.solana)

    def encrypt(self, text: str) -> str:
        return self.crypto.encrypt(text.encode()).decode()

    def decrypt(self, token: str) -> str:
        return self.crypto.decrypt(token.encode()).decode()


def _fernet(settings: Settings, keys: KeyStore) -> Fernet:
    configured = settings.data_encryption_key.get_secret_value()
    if configured:
        return Fernet(configured.encode())
    path = keys.directory / "data.fernet"  # dev convenience: generated once, git-ignored with keys/
    if not path.exists():
        keys.directory.mkdir(parents=True, exist_ok=True)
        path.write_bytes(Fernet.generate_key())
    return Fernet(path.read_bytes())


def build_payments(settings: Settings) -> PaymentProvider:
    if settings.payment_provider == "tbc":
        return TBCClient(
            name="tbc",
            base_url=settings.tbc_base_url,
            apikey=settings.tbc_apikey.get_secret_value(),
            client_id=settings.tbc_client_id.get_secret_value(),
            client_secret=settings.tbc_client_secret.get_secret_value(),
            callback_url=settings.tbc_callback_url,
            timeout_s=settings.tbc_timeout_s,
        )
    return TBCClient(  # same client, mock base URL and test credentials (see mock_tbc/app.py)
        name="mock",
        base_url=settings.mock_tbc_url,
        apikey="mock-apikey",
        client_id="mock-client",
        client_secret="mock-secret",  # noqa: S106 — public test credential of the local mock
        callback_url=settings.tbc_callback_url,
        timeout_s=settings.tbc_timeout_s,
    )


def build_llm_factory(settings: Settings) -> Callable[[str], LLM]:
    if settings.llm_provider == "replay":
        return ReplayLLM
    meter = SpendMeter(settings.llm_daily_spend_cap_usd)
    llm = AnthropicLLM(
        api_key=settings.llm_api_key.get_secret_value(),
        model=settings.llm_model,
        effort=settings.llm_effort,
        timeout_s=settings.llm_timeout_s,
        meter=meter,
    )
    return lambda _scenario: llm


def build_context(settings: Settings) -> AppContext:
    keys = KeyStore(settings.keys_dir)
    keys.generate(OWNER_KEY_ID)
    merchants = MCPMerchants(
        {
            "merchant_kava": settings.merchant_kava_url,
            "merchant_marcvali": settings.merchant_marcvali_url,
            "merchant_mshenebeli": settings.merchant_mshenebeli_url,
        },
        timeout_s=settings.merchant_timeout_s,
    )
    from control_plane.notify.notifier import Notifier

    ctx = AppContext(
        settings,
        keys,
        merchants,
        build_payments(settings),
        build_llm_factory(settings),
        _fernet(settings, keys),
    )
    ctx.notifier = Notifier(settings)
    from control_plane.rails.solana.runtime import build_rail

    ctx.solana = build_rail(settings)
    if settings.ciba_enabled and settings.payment_provider == "mock":
        from control_plane.approvals.ciba import CibaClient

        ctx.ciba = CibaClient(
            base_url=settings.mock_tbc_url, client_id="mock-client", timeout_s=settings.tbc_timeout_s
        )
    return ctx


_current: AppContext | None = None


def set_context(ctx: AppContext) -> None:
    global _current
    _current = ctx


def get_context() -> AppContext:
    if _current is None:
        raise RuntimeError("AppContext not initialised")
    return _current
