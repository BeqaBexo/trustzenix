"""RailRouter (spec-solana §2.4): the rail is chosen by code from data, never by the LLM. Pure function."""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class RailFacts:
    mandate_rails: tuple[str, ...]  # order = the owner's preference when nothing else decides
    merchant_rails: tuple[str, ...]
    card_ready: bool  # a card is bound to the active mandate
    solana_ready: bool  # active Solana method, rail enabled and not halted
    has_usdc_price: bool  # the merchant signed a USDC price for this cart
    total_gel_minor: int
    bank_tx_cap_minor: int
    bank_day_left_minor: int
    preferred: str | None = None


@dataclass(frozen=True)
class RailChoice:
    rail: str | None
    reason: str  # stable code for the audit log and the UI
    candidates: tuple[str, ...] = ()


def choose(f: RailFacts) -> RailChoice:
    ready = {"tbc": f.card_ready, "solana": f.solana_ready and f.has_usdc_price}
    candidates = [r for r in f.mandate_rails if r in f.merchant_rails and ready.get(r, False)]
    over_card = f.total_gel_minor > f.bank_tx_cap_minor or f.total_gel_minor > f.bank_day_left_minor
    if over_card and "tbc" in candidates:
        candidates.remove("tbc")
        if not candidates:
            return RailChoice(None, "over_card_limit")
    if not candidates:
        return RailChoice(None, "no_rail")
    if f.preferred in candidates:
        return RailChoice(f.preferred, "preferred", tuple(candidates))
    reason = "card_limit" if over_card else "mandate_order"
    return RailChoice(candidates[0], reason, tuple(candidates))
