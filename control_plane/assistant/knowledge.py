"""ZenixBot knowledge: curated product topics (data in knowledge.json) and a small keyword retriever."""

from __future__ import annotations

import json
from dataclasses import dataclass
from functools import cache
from pathlib import Path
from typing import Literal

Lang = Literal["ka", "en"]
_PATH = Path(__file__).with_name("knowledge.json")


@dataclass(frozen=True)
class Topic:
    id: str
    source: str
    route: str
    keywords: tuple[str, ...]
    text: dict[str, str]


@cache
def topics() -> tuple[Topic, ...]:
    raw = json.loads(_PATH.read_text(encoding="utf-8"))["topics"]
    return tuple(
        Topic(
            t["id"],
            t["source"],
            t["route"],
            tuple(k.lower() for k in t["keywords"]),
            {"ka": t["ka"], "en": t["en"]},
        )
        for t in raw
    )


def search(question: str, limit: int = 3) -> list[Topic]:
    """Topics ranked by keyword hits (substring, case-insensitive: Georgian stems match inflected words)."""
    q = question.lower()
    scored = [(sum(k in q for k in t.keywords), i, t) for i, t in enumerate(topics())]
    return [t for score, _, t in sorted(scored, key=lambda x: (-x[0], x[1])) if score > 0][:limit]
