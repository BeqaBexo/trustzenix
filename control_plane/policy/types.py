"""Inputs and outputs of the Policy Engine. Plain frozen data: the engine never touches the DB or an LLM."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from typing import Literal

from control_plane.firewall.binding import BindingResult
from control_plane.mandates.schema import CartMandate, IntentMandate, StandingMandate

CheckStatus = Literal["pass", "needs_approval", "fail"]
Decision = Literal["allow", "needs_approval", "deny"]


@dataclass(frozen=True)
class CheckResult:
    id: str
    status: CheckStatus
    code: str  # stable key for UI translation (locales/*.json → policy.<code>)
    detail: str  # English fallback text
    params: dict = field(default_factory=dict)

    def as_json(self) -> dict:
        return {
            "id": self.id,
            "status": self.status,
            "code": self.code,
            "detail": self.detail,
            "params": self.params,
        }


@dataclass(frozen=True)
class MandateState:
    body: StandingMandate
    status: str
    body_hash: str
    signature: str
    public_key_b64: str


@dataclass(frozen=True)
class RegistryEntry:
    merchant_id: str
    payee: str
    public_key_b64: str
    active: bool
    currency: str = "GEL"
    accepted_rails: tuple[str, ...] = ("tbc",)
    solana_wallet: str | None = None  # the only payee a Solana settlement may name (R3)


@dataclass(frozen=True)
class CartState:
    body: CartMandate
    cart_hash: str
    intent: IntentMandate
    intent_hash: str
    quote_payload: dict
    search_total_minor: int


@dataclass(frozen=True)
class SpendState:
    month_spent_minor: int
    today_card_minor: int  # card payments only: bank caps never count a Solana settlement
    usdc_spent_base: int = 0  # under the active mandate (held + settled − returned), 6-decimal base units


@dataclass(frozen=True)
class RailReadiness:
    """Facts about the Solana rail at evaluation time, read by code (never by the agent)."""

    method_active: bool = False
    halted: bool = True
    mint: str = ""
    cluster: str = ""
    max_order_base: int = 0


@dataclass(frozen=True)
class PolicyInput:
    mandate: MandateState
    cart: CartState
    registry: RegistryEntry | None
    spend: SpendState
    kill_switch_engaged: bool
    binding: BindingResult | None
    merchant_is_new: bool
    now: datetime
    solana: RailReadiness = field(default_factory=RailReadiness)
    repeat_cap_minor: int | None = None  # US-16: a Human-Not-Present repeat run pays alone only up to this


@dataclass(frozen=True)
class PolicyResult:
    decision: Decision
    checks: list[CheckResult]
    risk_score: int
    risk_factors: list[str]
    blocked_by: str | None
    also_denied: list[str] = field(default_factory=list)

    def as_json(self) -> dict:
        return {
            "decision": self.decision,
            "checks": [c.as_json() for c in self.checks],
            "risk_score": self.risk_score,
            "risk_factors": self.risk_factors,
            "blocked_by": self.blocked_by,
            "also_denied": self.also_denied,
        }
