"""Typed settings loaded from environment / .env (spec §14.1). The only place secrets are read."""

from __future__ import annotations

from decimal import Decimal
from functools import lru_cache
from typing import Annotated, Literal

from pydantic import Field, SecretStr, field_validator
from pydantic_settings import BaseSettings, NoDecode, SettingsConfigDict


def _csv(value: object) -> object:
    if isinstance(value, str):
        return [part.strip() for part in value.split(",") if part.strip()]
    return value


CsvList = Annotated[list[str], NoDecode]


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    # Mode
    demo_mode: bool = True
    demo_sample_activity: bool = True  # fill a new demo company with sample requests/payments (ADR-0032)
    payment_provider: Literal["mock", "tbc"] = "mock"
    tbc_agent_mode: Literal["recurring", "redirect"] = "recurring"
    approval_channel: Literal["web", "telegram", "sms", "ciba_mock"] = "web"
    llm_provider: Literal["anthropic", "replay"] = "replay"
    llm_model: str = "claude-opus-5-5"
    llm_effort: Literal["low", "medium", "high"] = "medium"
    llm_api_key: SecretStr = SecretStr("")
    llm_daily_spend_cap_usd: float = 10.0
    assistant_daily_spend_cap_usd: float = 2.0  # ZenixBot (ADR-0009), separate from the purchase agent
    # Home alerts (ADR-0010): thresholds are data
    alert_budget_pct: int = 90
    alert_mandate_days: int = 14
    alert_window_days: int = 7
    # Receipts (ADR-0011): informational equivalents at the National Bank of Georgia official rate
    fx_provider: Literal["nbg", "off"] = "nbg"
    nbg_rates_url: str = "https://nbg.gov.ge/gw/api/ct/monetarypolicy/currencies/en/json/"
    fx_currencies: list[str] = ["USD", "EUR", "GBP", "CAD"]  # what sources may quote (ADR-0025)
    fx_timeout_s: float = 5.0
    fx_max_age_days: int = 3  # weekends/holidays; older → foreign-currency offers are not shown (fail closed)
    fx_sync_check_s: int = 3600  # the daily job checks hourly whether today's rates are stored
    receipt_prefix: str = "TZ"
    default_lang: Literal["ka", "en"] = "ka"

    # TBC E-Commerce
    tbc_base_url: str = "https://test-api.tbcbank.ge"
    tbc_apikey: SecretStr = SecretStr("")
    tbc_client_id: SecretStr = SecretStr("")
    tbc_client_secret: SecretStr = SecretStr("")
    tbc_callback_url: str = "http://localhost:8000/tbc/callback"
    tbc_callback_ips: CsvList = Field(
        default_factory=lambda: ["193.104.20.44", "193.104.20.45", "185.52.80.44", "185.52.80.45"]
    )
    mock_tbc_url: str = "http://localhost:8100"
    # Flitt (ADR-0028 §D): "mock" = the contract double on the mock service with Flitt's public test merchant;
    # "live" = FLITT_BASE_URL with the merchant's own id and payment key from .env. "off" = not offered.
    flitt_mode: Literal["off", "mock", "live"] = "mock"
    flitt_base_url: str = "https://pay.flitt.com"
    flitt_merchant_id: SecretStr = SecretStr("")
    flitt_payment_key: SecretStr = SecretStr("")
    flitt_callback_url: str = ""  # optional: the Guard asks the status itself
    # TBC ID CIBA (US-17): only the mock is wired; the real one needs TBC's client certificate (ADR-0017)
    ciba_enabled: bool = True
    ciba_login_hint: str = ""  # PNOGE-<personal number> or +995…; empty = the owner's verified phone
    ciba_app_url: str = "http://localhost:8100/mock/ciba/app"  # the simulated bank app, for the demo

    # Merchants
    merchant_kava_url: str = "http://localhost:9001/mcp"
    merchant_marcvali_url: str = "http://localhost:9002/mcp"
    merchant_mshenebeli_url: str = "http://localhost:9003/mcp"
    imported_merchant_trust: int = 60  # hosted CSV merchants start lower: custodial key (ADR-0013)

    # SMS
    sms_enabled: bool = False
    sms_provider: Literal["console", "smsoffice", "smsto"] = "console"
    sms_api_key: SecretStr = SecretStr("")
    sms_sender: str = "TrustZenix"
    public_base_url: str = "http://localhost:4200"

    # Security
    operator_token: SecretStr = SecretStr("")
    session_secret: SecretStr = SecretStr("")
    access_code: SecretStr = SecretStr("")
    data_encryption_key: SecretStr = SecretStr("")
    cors_origins: CsvList = Field(default_factory=lambda: ["http://localhost:4200"])
    keys_dir: str = "keys"
    owner_email: str = "nino@sadarbazo.example"  # the tenant owner's account, created by the seed (ADR-0015)
    owner_password: SecretStr = SecretStr("")  # optional; without it the owner sets one after the demo entry
    # Google sign-in (ADR-0018). Without a client id, demo mode uses the simulated Google in MockTBC.
    google_client_id: str = ""
    google_client_secret: SecretStr = SecretStr("")
    google_allowed_emails: CsvList = Field(default_factory=list)  # besides OWNER_EMAIL; case-insensitive
    google_auth_url: str = "https://accounts.google.com/o/oauth2/v2/auth"
    google_token_url: str = "https://oauth2.googleapis.com/token"  # noqa: S105 — a URL
    google_timeout_s: float = 10.0
    google_mock_public_url: str = "http://localhost:8100"  # where the browser reaches the simulated Google
    # One sign-in code for everyone, for testing only: honoured only while DEMO_MODE=true (ADR-0018 §3)
    telegram_bot_token: SecretStr = SecretStr("")
    telegram_owner_chat_id: str = ""  # numeric user id; the only account whose presses count (ADR-0012)

    # Solana Devnet rail (spec-solana §6.4, ADR-0016). Off = the system behaves exactly as without it.
    solana_enabled: bool = False
    solana_cluster: str = "devnet"  # devnet | localnet (in-process SVM, demo/tests only); anything else = E16
    solana_rpc_url: str = "https://api.devnet.solana.com"
    solana_usdc_mint: str = "4zMMC9srt5Ri5X14GAgXhaHii3GnPAEERYPJgZJDncDU"  # Circle devnet USDC, 6 decimals
    solana_commitment: Literal["confirmed", "finalized"] = "confirmed"
    solana_hold_ttl_min: int = 30
    solana_max_order_usdc: Decimal = Decimal("500")
    solana_fee_payer_min_sol: Decimal = Decimal("0.5")
    solana_explorer_base: str = "https://explorer.solana.com"
    solana_timeout_s: float = 10.0
    solana_reconcile_s: int = 60
    solana_localnet_faucet_usdc: Decimal = Decimal("250")  # managed test wallet top-up on localnet only
    wallet_master_key: SecretStr = SecretStr("")  # base64, 32 bytes; generated in KEYS_DIR in demo mode

    # Database (ADR-0020 §1): the app connects as a role that owns nothing and is subject to RLS;
    # the owner URL is for migrations (and the demo reset) only, never for serving requests.
    database_url: str = "postgresql+psycopg://trustzenix_app:trustzenix_app@localhost:5432/trustzenix"
    database_owner_url: SecretStr = SecretStr("")

    # Timeouts in seconds (§8.2) and timing rules (§10.5, US-06)
    tbc_timeout_s: float = 10.0
    merchant_timeout_s: float = 5.0
    llm_timeout_s: float = 30.0
    telegram_timeout_s: float = 10.0
    approval_window_s: int = 300
    payment_token_ttl_s: int = 600
    intent_ttl_s: int = 1800
    reconcile_interval_s: int = 15
    agent_max_turns: int = 8

    _split = field_validator("tbc_callback_ips", "cors_origins", "google_allowed_emails", mode="before")(_csv)

    # Mail (ADR-0021 §7): empty SMTP_HOST = messages go to the log (development)
    smtp_host: str = ""
    smtp_port: int = 587
    smtp_user: str = ""
    smtp_password: SecretStr = SecretStr("")
    smtp_timeout_s: float = 10.0
    mail_from: str = "TrustZenix <no-reply@trustzenix.local>"

    @property
    def payments_are_test(self) -> bool:
        """Mock, or TBC's sandbox host: the only places the demo may run (ADR-0021 §3)."""
        from urllib.parse import urlparse

        if self.payment_provider == "mock":
            return True
        return (urlparse(self.tbc_base_url).hostname or "").startswith("test-api.")

    @property
    def hold_max_seconds(self) -> int:
        """Hold-to-Verify deadline: 2 minutes in demo, 30 days in production (§10.5)."""
        return 120 if self.demo_mode else 30 * 24 * 3600


@lru_cache
def get_settings() -> Settings:
    return Settings()
