"""Builders for a fully valid, signed Mandate → Intent → Cart chain. Tests break exactly one thing."""

from __future__ import annotations

from dataclasses import replace
from datetime import datetime, timedelta
from decimal import Decimal
from typing import Any

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from control_plane.canonical import content_hash
from control_plane.firewall.binding import Candidate, CandidateLine, OfferFacts, bind
from control_plane.mandates.schema import (
    CartLine,
    CartMandate,
    IntentMandate,
    Limits,
    MandateTerms,
    Principal,
    StandingMandate,
    Weights,
)
from control_plane.mandates.signer import public_key_b64, sign_payload
from control_plane.money import to_major
from control_plane.policy.types import (
    CartState,
    MandateState,
    PolicyInput,
    RegistryEntry,
    SpendState,
)

NOW = datetime.fromisoformat("2026-12-07T12:00:00+04:00")
OWNER_KEY = Ed25519PrivateKey.generate()
MERCHANT_KEY = Ed25519PrivateKey.generate()
PAYEE = "GE29TB0000000000000001"


def terms(**overrides: Any) -> MandateTerms:
    base: dict[str, Any] = {
        "source_text": "თვეში 900 ლარამდე, ყავა, ჭიქები და რძე, მხოლოდ ნაცნობი მომწოდებლები. "
        "300 ლარზე მეტი — მკითხე.",
        "limits": Limits(
            monthly_cap=Decimal("900.00"),
            per_order_cap=Decimal("600.00"),
            approval_threshold=Decimal("300.00"),
        ),
        "allowed_categories": ["coffee_beans", "cups", "lids", "milk"],
        "allowed_merchants": ["merchant_kava", "merchant_marcvali"],
        "valid_from": datetime.fromisoformat("2026-12-01T00:00:00+04:00"),
        "valid_until": datetime.fromisoformat("2026-12-31T23:59:59+04:00"),
    }
    base.update(overrides)
    return MandateTerms(**base)


def mandate(**term_overrides: Any) -> StandingMandate:
    return StandingMandate(
        id="mnd_7Q2K9",
        version=1,
        principal=Principal(business="Cafe Sadarbazo", person="Nino B.", role="manager"),
        agent_id="agent_procure_01",
        terms=terms(**term_overrides),
    )


def mandate_state(body: StandingMandate | None = None, status: str = "active") -> MandateState:
    body = body or mandate()
    payload = body.signing_payload()
    return MandateState(
        body, status, content_hash(payload), sign_payload(OWNER_KEY, payload), public_key_b64(OWNER_KEY)
    )


def intent(m: MandateState) -> IntentMandate:
    return IntentMandate(
        id="int_01",
        run_id="run_42",
        parent=m.body.id,
        parent_version=1,
        parent_hash=m.body_hash,
        request="შეუკვეთე 500 ჭიქა და 2 კგ ყავა",
        expires_at=NOW + timedelta(minutes=30),
    )


def kava_lines() -> list[CartLine]:
    return [
        CartLine(
            sku="CUP-350-500",
            title="Paper cup 350ml x500",
            category="cups",
            qty=1,
            unit_price=Decimal("96.00"),
            quality=88,
            delivery_days=2,
        ),
        CartLine(
            sku="BEAN-ETH-1KG",
            title="Ethiopia beans 1kg",
            category="coffee_beans",
            qty=2,
            unit_price=Decimal("122.00"),
            quality=94,
            delivery_days=2,
        ),
    ]


def quote_for(lines: list[CartLine], *, payee: str = PAYEE, delta_minor: int = 0) -> dict:
    total = sum(int(line.unit_price * 100) * line.qty for line in lines) + delta_minor
    return {
        "quote_id": "q_88",
        "merchant_id": "merchant_kava",
        "lines": [{"sku": line.sku, "qty": line.qty, "unit_price": str(line.unit_price)} for line in lines],
        "total": str(to_major(total)),
        "currency": "GEL",
        "payee": payee,
        "delivery_days": max(line.delivery_days for line in lines),
        "price_valid_until": (NOW + timedelta(minutes=15)).isoformat(),
    }


def cart_state(
    m: MandateState,
    *,
    lines: list[CartLine] | None = None,
    payee: str = PAYEE,
    quote_delta_minor: int = 0,
    search_total_minor: int | None = None,
    signer: Ed25519PrivateKey = MERCHANT_KEY,
) -> CartState:
    lines = lines or kava_lines()
    it = intent(m)
    it_hash = content_hash(it.model_dump(mode="json"))
    quote = quote_for(lines, payee=payee, delta_minor=quote_delta_minor)
    body = CartMandate(
        id="cart_01",
        intent=it.id,
        intent_hash=it_hash,
        merchant_id="merchant_kava",
        payee=payee,
        lines=lines,
        total=Decimal(quote["total"]),
        delivery_days=quote["delivery_days"],
        merchant_quote_id=quote["quote_id"],
        merchant_signature=sign_payload(signer, quote),
        price_valid_until=datetime.fromisoformat(quote["price_valid_until"]),
        agent_score=88,
        agent_rationale="Cheapest complete basket, 2-day delivery",
    )
    search = (
        search_total_minor if search_total_minor is not None else int(body.total * 100) - quote_delta_minor
    )
    return CartState(body, content_hash(body.signed_payload()), it, it_hash, quote, search)


OFFERS = {
    ("merchant_kava", "CUP-350-500"): OfferFacts("merchant_kava", "CUP-350-500", "cups", 9600, 40, 2, 88),
    ("merchant_kava", "BEAN-ETH-1KG"): OfferFacts(
        "merchant_kava", "BEAN-ETH-1KG", "coffee_beans", 12200, 25, 2, 94
    ),
    ("merchant_marcvali", "CUP-350-500"): OfferFacts(
        "merchant_marcvali", "CUP-350-500", "cups", 10500, 60, 3, 80
    ),
    ("merchant_marcvali", "BEAN-ETH-1KG"): OfferFacts(
        "merchant_marcvali", "BEAN-ETH-1KG", "coffee_beans", 12800, 30, 3, 82
    ),
}
TRUST = {"merchant_kava": 95, "merchant_marcvali": 92}
KAVA = Candidate(
    (CandidateLine("merchant_kava", "CUP-350-500", 1), CandidateLine("merchant_kava", "BEAN-ETH-1KG", 2))
)
MARCVALI = Candidate(
    (
        CandidateLine("merchant_marcvali", "CUP-350-500", 1),
        CandidateLine("merchant_marcvali", "BEAN-ETH-1KG", 2),
    )
)
SPLIT = Candidate(
    (CandidateLine("merchant_marcvali", "CUP-350-500", 1), CandidateLine("merchant_kava", "BEAN-ETH-1KG", 2))
)


def binding(chosen: int = 0, agent_score: int | None = None, offers: dict | None = None):
    candidates = [KAVA, MARCVALI, SPLIT]
    result = bind(candidates, chosen, 0, offers or OFFERS, TRUST, Weights(), 3)
    stated = result.recomputed_score if agent_score is None else agent_score
    return bind(candidates, chosen, stated, offers or OFFERS, TRUST, Weights(), 3)


def registry(**overrides: Any) -> RegistryEntry:
    base = {
        "merchant_id": "merchant_kava",
        "payee": PAYEE,
        "public_key_b64": public_key_b64(MERCHANT_KEY),
        "active": True,
    }
    base.update(overrides)
    return RegistryEntry(**base)


def policy_input(**overrides: Any) -> PolicyInput:
    m = overrides.pop("mandate_state", None) or mandate_state()
    base: dict[str, Any] = {
        "mandate": m,
        "cart": cart_state(m),
        "registry": registry(),
        "spend": SpendState(month_spent_minor=0, today_card_minor=0),
        "kill_switch_engaged": False,
        "binding": binding(),
        "merchant_is_new": False,
        "now": NOW,
    }
    base.update(overrides)
    return PolicyInput(**base)


def with_total(p: PolicyInput, gel: str) -> PolicyInput:
    """Same valid chain, single line priced so the total is exactly `gel`."""
    line = CartLine(
        sku="CUP-350-500",
        title="Paper cup",
        category="cups",
        qty=1,
        unit_price=Decimal(gel),
        quality=88,
        delivery_days=2,
    )
    return replace(p, cart=cart_state(p.mandate, lines=[line]))
