"""What the analyst reads (a brief) and what it gives back (an assessment). Pure; no I/O.

The brief is built from typed facts only: the request's criteria, the offer's attributes and numbers, the
deterministic checks, and short policy texts that already passed the firewall's detectors at the source
adapter. The assessment is validated with hard caps before it is stored or shown.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

MAX_POINTS = 5
MAX_TEXT = 220


class Recommendation(StrEnum):
    BUY = "BUY"
    WAIT = "WAIT"
    SKIP = "SKIP"


@dataclass(frozen=True)
class Brief:
    candidate_id: int
    title: str
    price: str  # decimal string, in the offer's currency
    currency: str
    match_score: int
    checks: list[dict[str, Any]]
    wanted: dict[str, Any]  # the request's (or line's) criteria
    attrs: dict[str, Any]  # the offer's journal attributes, without the facts
    facts: dict[str, Any] = field(
        default_factory=dict
    )  # stock, rating, discount, min_order, reviews, policies
    limit: str | None = None  # the price limit the request set (same currency as the comparison), if any
    quantity: int | None = None

    def digest(self) -> str:
        body = json.dumps(self.__dict__, sort_keys=True, ensure_ascii=False, default=str)
        return hashlib.sha256(body.encode()).hexdigest()


class Bilingual(BaseModel):
    model_config = ConfigDict(extra="forbid")
    ka: str = Field(min_length=1, max_length=MAX_TEXT)
    en: str = Field(min_length=1, max_length=MAX_TEXT)


class ModelAssessment(BaseModel):
    """The exact shape the LLM must return (structured output); anything else is refused."""

    model_config = ConfigDict(extra="forbid")
    summary: Bilingual
    pros: list[Bilingual] = Field(max_length=MAX_POINTS)
    cons: list[Bilingual] = Field(max_length=MAX_POINTS)
    risks: list[Bilingual] = Field(max_length=MAX_POINTS)
    recommendation: Recommendation
    value_score: int = Field(ge=0, le=100)
    confidence: int = Field(ge=0, le=100)


@dataclass
class Assessment:
    """Either mode, one shape. Points: {"code", "p"} (rule texts from the DB) or {"text": {"ka", "en"}}."""

    mode: str  # rules | llm
    recommendation: Recommendation
    value_score: int
    confidence: int
    summary: dict[str, Any]
    pros: list[dict[str, Any]] = field(default_factory=list)
    cons: list[dict[str, Any]] = field(default_factory=list)
    risks: list[dict[str, Any]] = field(default_factory=list)
    model: str | None = None

    @classmethod
    def from_model(cls, out: ModelAssessment, model: str) -> Assessment:
        def pts(items: list[Bilingual]) -> list[dict[str, Any]]:
            return [{"text": b.model_dump()} for b in items]

        return cls(
            "llm", out.recommendation, out.value_score, out.confidence,
            {"text": out.summary.model_dump()}, pts(out.pros), pts(out.cons), pts(out.risks), model,
        )  # fmt: skip


def safer(rules: Assessment, llm: Assessment) -> Assessment:
    """The model may only make a decision safer: it can turn BUY into WAIT/SKIP, never the other way."""
    order = {Recommendation.SKIP: 0, Recommendation.WAIT: 1, Recommendation.BUY: 2}
    if order[llm.recommendation] > order[rules.recommendation]:
        llm.recommendation = rules.recommendation
    return llm
