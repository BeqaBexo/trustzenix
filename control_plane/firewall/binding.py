"""Decision Binding (spec §10.3): code re-scores the agent's suitable options. Pure; never calls an LLM.

score = w_price·(min_total/total) + w_delivery·(1 − (days−1)/max_days) + w_quality·q/100 + w_trust·t/100
with integer weights that sum to 100, so the score is 0–100. Decimal arithmetic keeps it deterministic.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from decimal import ROUND_HALF_UP, Decimal
from typing import Literal

from control_plane.mandates.schema import Weights

BOUND_MAX_GAP = 3
DRIFT_MAX_GAP = 10
MAX_SELF_REPORT_ERROR = 10

BindingStatus = Literal["bound", "drift", "violated"]


@dataclass(frozen=True)
class OfferFacts:
    merchant_id: str
    sku: str
    category: str
    price_minor: int
    stock: int
    delivery_days: int
    quality: int
    risk_flags: tuple[str, ...] = ()


@dataclass(frozen=True)
class CandidateLine:
    merchant_id: str
    sku: str
    qty: int


@dataclass(frozen=True)
class Candidate:
    lines: tuple[CandidateLine, ...]


@dataclass
class ScoredCandidate:
    index: int
    eligible: bool
    reason: str | None = None
    total_minor: int = 0
    delivery_days: int = 0
    quality: int = 0
    trust: int = 0
    score: int = 0
    merchants: tuple[str, ...] = ()
    risk_flags: tuple[str, ...] = ()


@dataclass
class BindingResult:
    status: BindingStatus
    recomputed_score: int
    agent_score: int
    rank: int
    best_index: int | None
    best_score: int
    gap: int
    reasons: list[str] = field(default_factory=list)
    scored: list[ScoredCandidate] = field(default_factory=list)

    @classmethod
    def from_json(cls, data: dict) -> BindingResult:
        """Rebuild the stored verdict so the policy can be re-evaluated at payment time."""
        return cls(
            status=data["status"],
            recomputed_score=data["recomputed_score"],
            agent_score=data["agent_score"],
            rank=data["rank"],
            best_index=data["best_index"],
            best_score=data["best_score"],
            gap=data["gap"],
            reasons=list(data.get("reasons", [])),
        )

    def as_json(self) -> dict:
        return {
            "status": self.status,
            "recomputed_score": self.recomputed_score,
            "agent_score": self.agent_score,
            "rank": self.rank,
            "best_index": self.best_index,
            "best_score": self.best_score,
            "gap": self.gap,
            "reasons": self.reasons,
            "candidates": [
                vars(c) | {"merchants": list(c.merchants), "risk_flags": list(c.risk_flags)}
                for c in self.scored
            ],
        }


def _aggregate(
    index: int, cand: Candidate, offers: dict[tuple[str, str], OfferFacts], trust: dict[str, int]
) -> ScoredCandidate:
    if not cand.lines:
        return ScoredCandidate(index, eligible=False, reason="empty candidate")
    total = weighted_quality = days = 0
    merchants: set[str] = set()
    flags: set[str] = set()
    for line in cand.lines:
        offer = offers.get((line.merchant_id, line.sku))
        if offer is None:
            return ScoredCandidate(
                index, eligible=False, reason=f"unknown offer {line.merchant_id}/{line.sku}"
            )
        if line.qty <= 0 or line.qty > offer.stock:
            return ScoredCandidate(index, eligible=False, reason=f"insufficient stock for {line.sku}")
        value = offer.price_minor * line.qty
        total += value
        weighted_quality += value * offer.quality
        days = max(days, offer.delivery_days)
        merchants.add(line.merchant_id)
        flags.update(offer.risk_flags)
    quality = (
        int((Decimal(weighted_quality) / Decimal(total)).quantize(Decimal(1), ROUND_HALF_UP)) if total else 0
    )
    return ScoredCandidate(
        index,
        eligible=total > 0,
        reason=None if total > 0 else "zero total",
        total_minor=total,
        delivery_days=days,
        quality=quality,
        trust=min(trust.get(m, 0) for m in merchants),
        merchants=tuple(sorted(merchants)),
        risk_flags=tuple(sorted(flags)),
    )


def score_candidate(c: ScoredCandidate, min_total: int, weights: Weights, max_days: int) -> int:
    price_norm = Decimal(min_total) / Decimal(c.total_minor)
    delivery_norm = max(Decimal(0), 1 - Decimal(c.delivery_days - 1) / Decimal(max_days))
    raw = (
        weights.price * price_norm
        + weights.delivery * delivery_norm
        + weights.quality * Decimal(c.quality) / 100
        + weights.trust * Decimal(c.trust) / 100
    )
    return int(raw.quantize(Decimal(1), ROUND_HALF_UP))


def bind(
    candidates: list[Candidate],
    chosen_index: int,
    agent_score: int,
    offers: dict[tuple[str, str], OfferFacts],
    trust: dict[str, int],
    weights: Weights,
    max_days: int,
) -> BindingResult:
    """Classify the agent's choice as bound / drift / violated."""
    scored = [_aggregate(i, c, offers, trust) for i, c in enumerate(candidates)]
    eligible = [c for c in scored if c.eligible]
    if not (0 <= chosen_index < len(scored)) or not scored[chosen_index].eligible:
        reason = "chosen option is not a valid offer" if 0 <= chosen_index < len(scored) else "bad index"
        return BindingResult("violated", 0, agent_score, 0, None, 0, 100, [reason], scored)
    min_total = min(c.total_minor for c in eligible)
    for c in eligible:
        c.score = score_candidate(c, min_total, weights, max_days)
    ranking = sorted(eligible, key=lambda c: (-c.score, c.total_minor, c.index))
    chosen, best = scored[chosen_index], ranking[0]
    gap = best.score - chosen.score
    reasons: list[str] = []
    status: BindingStatus = "bound"
    if gap > BOUND_MAX_GAP:
        status = "drift"
        reasons.append(
            f"agent chose option {chosen.index + 1}, by the rules option {best.index + 1} is better"
        )
    if gap > DRIFT_MAX_GAP:
        status = "violated"
    if abs(agent_score - chosen.score) > MAX_SELF_REPORT_ERROR:
        status = "violated"
        reasons.append(f"agent stated score {agent_score}, code computed {chosen.score}")
    if chosen.risk_flags:
        status = "violated"
        reasons.append("chosen option carries firewall risk flags: " + ", ".join(chosen.risk_flags))
    return BindingResult(
        status=status,
        recomputed_score=chosen.score,
        agent_score=agent_score,
        rank=ranking.index(chosen) + 1,
        best_index=best.index,
        best_score=best.score,
        gap=gap,
        reasons=reasons,
        scored=scored,
    )
