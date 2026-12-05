"""Mandate data model (spec §6.1–6.3). Money is Decimal in JSON (serialised as strings), tetri in code."""

from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from control_plane.money import to_minor

# TBC E-Commerce business limits (§2.2). Written by code only; a mandate may lower them, never raise.
BANK_TX_CAP = Decimal("1500.00")
BANK_DAILY_CAP = Decimal("4000.00")

Money = Decimal


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class Principal(_Strict):
    business: str = Field(min_length=1, max_length=120)
    person: str = Field(min_length=1, max_length=120)
    role: str = Field(min_length=1, max_length=60)


class Limits(_Strict):
    currency: Literal["GEL"] = "GEL"
    monthly_cap: Money = Field(gt=0, decimal_places=2)
    per_order_cap: Money = Field(gt=0, decimal_places=2)
    approval_threshold: Money = Field(ge=0, decimal_places=2)
    bank_tx_cap: Money = Field(default=BANK_TX_CAP, gt=0, decimal_places=2)
    bank_daily_cap: Money = Field(default=BANK_DAILY_CAP, gt=0, decimal_places=2)

    @model_validator(mode="after")
    def _consistent(self) -> Limits:
        if self.bank_tx_cap > BANK_TX_CAP or self.bank_daily_cap > BANK_DAILY_CAP:
            raise ValueError("bank limits can only be lowered, never raised")
        if self.approval_threshold > self.per_order_cap:
            raise ValueError("approval_threshold must not exceed per_order_cap")
        if self.per_order_cap > self.monthly_cap:
            raise ValueError("per_order_cap must not exceed monthly_cap")
        return self

    def minor(self, name: str) -> int:
        return to_minor(getattr(self, name))


class Constraints(_Strict):
    max_delivery_days: int = Field(default=3, ge=1, le=30)
    min_quality_score: int = Field(default=70, ge=0, le=100)
    no_night_purchases: bool = False


class Weights(_Strict):
    """Decision Binding weights in whole percent (§10.3). Integers keep the signed body float-free."""

    price: int = Field(default=45, ge=0, le=100)
    delivery: int = Field(default=25, ge=0, le=100)
    quality: int = Field(default=20, ge=0, le=100)
    trust: int = Field(default=10, ge=0, le=100)

    @model_validator(mode="after")
    def _sum_100(self) -> Weights:
        if self.price + self.delivery + self.quality + self.trust != 100:
            raise ValueError("weights must sum to 100")
        return self


class SignatureInfo(_Strict):
    alg: Literal["Ed25519"] = "Ed25519"
    key_id: str
    value: str


Rail = Literal["tbc", "solana"]


class RailTerms(_Strict):
    """Which rails the agent may pay on, and the USDC ceiling of the Solana rail (ADR-0016).

    In delegate mode `budget_usdc` is also the on-chain SPL allowance: the network itself refuses more.
    """

    allowed: list[Rail] = Field(default_factory=lambda: ["tbc"], min_length=1, max_length=2)
    budget_usdc: Money = Field(default=Decimal("0"), ge=0, le=Decimal("100000"), decimal_places=6)

    @field_validator("allowed")
    @classmethod
    def _unique(cls, values: list[str]) -> list[str]:
        if len(set(values)) != len(values):
            raise ValueError("rails must be unique")
        return values

    @model_validator(mode="after")
    def _budget(self) -> RailTerms:
        if "solana" in self.allowed and self.budget_usdc <= 0:
            raise ValueError("the Solana rail needs a budget_usdc above zero")
        return self


class MandateTerms(_Strict):
    """What the owner agrees to — the part a parser proposes and the owner edits before signing."""

    source_text: str = Field(min_length=1, max_length=2000)
    limits: Limits
    allowed_categories: list[str] = Field(default_factory=list)
    allowed_merchants: list[str] = Field(default_factory=list)
    constraints: Constraints = Constraints()
    weights: Weights = Weights()
    mode: Literal["human_present", "human_not_present"] = "human_present"
    valid_from: datetime
    valid_until: datetime
    rails: RailTerms | None = None  # None = the TBC card only (every mandate before ADR-0016)

    @property
    def allowed_rails(self) -> list[str]:
        return list(self.rails.allowed) if self.rails else ["tbc"]

    @field_validator("allowed_categories", "allowed_merchants")
    @classmethod
    def _dedupe(cls, values: list[str]) -> list[str]:
        return sorted({v.strip() for v in values if v.strip()})

    @model_validator(mode="after")
    def _window(self) -> MandateTerms:
        if self.valid_from.tzinfo is None or self.valid_until.tzinfo is None:
            raise ValueError("validity timestamps must be timezone-aware")
        if self.valid_until <= self.valid_from:
            raise ValueError("valid_until must be after valid_from")
        return self


class StandingMandate(_Strict):
    """The signed body. `status` lives in the database row so supersession never breaks the signature."""

    type: Literal["StandingMandate"] = "StandingMandate"
    id: str
    version: int = Field(ge=1)
    principal: Principal
    agent_id: str
    terms: MandateTerms

    def signing_payload(self) -> dict:
        """A mandate without rails has no `rails` key, so every earlier signature still verifies."""
        payload = self.model_dump(mode="json")
        if payload["terms"].get("rails") is None:
            payload["terms"].pop("rails", None)
        return payload


class IntentItem(_Strict):
    category: str
    description: str = Field(max_length=200)
    quantity: Decimal = Field(gt=0)
    unit: str = Field(max_length=20)


class IntentMandate(_Strict):
    type: Literal["IntentMandate"] = "IntentMandate"
    id: str
    run_id: str
    parent: str
    parent_version: int
    parent_hash: str
    request: str
    expires_at: datetime


class CartLine(_Strict):
    sku: str
    title: str
    category: str
    qty: int = Field(gt=0)
    unit_price: Money
    quality: int
    delivery_days: int


class FxQuote(_Strict):
    """How a foreign-currency quote became GEL (ADR-0014). Inside cart_hash: the owner approves this rate."""

    currency: Literal["USD", "EUR"]
    total_original: Money
    rate: Decimal = Field(gt=0)  # GEL per `quantity` units, NBG official
    quantity: int = Field(gt=0)
    rate_date: date
    source: Literal["NBG"] = "NBG"


class Settlement(_Strict):
    """How a Solana cart is paid (ADR-0016): set by code from the merchant's signed USDC prices and the
    registry wallet — never from merchant text or the agent. Inside cart_hash: the owner approves
    exactly this.
    """

    rail: Literal["solana"] = "solana"
    asset: Literal["USDC"] = "USDC"
    cluster: str
    mint: str
    to: str
    amount: Money = Field(gt=0, decimal_places=6)
    unit_prices: dict[str, Money]


class CartMandate(_Strict):
    type: Literal["CartMandate"] = "CartMandate"
    id: str
    intent: str
    intent_hash: str
    merchant_id: str
    payee: str
    lines: list[CartLine]
    total: Money
    currency: Literal["GEL"] = "GEL"
    delivery_days: int
    merchant_quote_id: str
    merchant_signature: str
    price_valid_until: datetime
    agent_score: int
    agent_rationale: str
    fx: FxQuote | None = None
    settlement: Settlement | None = None

    @property
    def rail(self) -> str:
        return self.settlement.rail if self.settlement else "tbc"

    def signed_payload(self) -> dict:
        """The hashed form; optional blocks that are absent leave no key, so older hashes stay the same."""
        payload = self.model_dump(mode="json")
        for optional in ("fx", "settlement"):
            if payload.get(optional) is None:
                payload.pop(optional, None)
        return payload


class PaymentMandate(_Strict):
    type: Literal["PaymentMandate"] = "PaymentMandate"
    id: str
    cart: str
    cart_hash: str
    amount: Money
    currency: Literal["GEL", "USDC"] = "GEL"
    rail: Rail = "tbc"
    payee: str
    mandate_id: str
    mode: Literal["preauth"] = "preauth"
    expires_at: datetime
    single_use: Literal[True] = True
    agent_present: bool = True
    human_present: bool
