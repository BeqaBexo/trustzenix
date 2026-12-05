"""LLM providers (spec §10.1, §11.3): `anthropic` (Claude via the official SDK) and `replay` (recorded turns).

The LLM only proposes. Nothing here can pay: the agent's tool list is fixed in agent/tools.py.
Any provider failure raises LLMUnavailable → the run is blocked with `llm_unavailable`; no money moves.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path
from typing import Any, Protocol

import anthropic

from control_plane import clock

FIXTURES = Path(__file__).resolve().parents[2] / "tests" / "fixtures" / "llm_replay"
# Claude Opus 5.5 list prices (USD/token) for the daily spend cap; an upper bound (cache reads are cheaper).
PRICE_IN, PRICE_OUT = 4 / 1_000_000, 20 / 1_000_000


class LLMUnavailable(Exception):
    """Provider error, timeout, refusal, spend cap or exhausted replay: fail closed."""


@dataclass
class ToolCall:
    id: str
    name: str
    input: dict[str, Any]


@dataclass
class LLMTurn:
    tool_calls: list[ToolCall]
    text: str
    stop_reason: str
    assistant_content: list[dict[str, Any]]  # appended verbatim to the history (thinking blocks included)
    usage: dict[str, int] = field(default_factory=dict)


class LLM(Protocol):
    async def turn(
        self, system: str, tools: list[dict[str, Any]], messages: list[dict[str, Any]]
    ) -> LLMTurn: ...


@dataclass
class SpendMeter:
    cap_usd: float
    day: date | None = None
    spent_usd: float = 0.0

    def check(self) -> None:
        today = clock.now().date()
        if self.day != today:
            self.day, self.spent_usd = today, 0.0
        if self.spent_usd >= self.cap_usd:
            raise LLMUnavailable("daily LLM spend cap reached")

    def add(self, usage: dict[str, int]) -> None:
        self.spent_usd += usage.get("input_tokens", 0) * PRICE_IN + usage.get("output_tokens", 0) * PRICE_OUT


class AnthropicLLM:
    """Claude via the official SDK: cached system prompt + tools, refusal fallbacks, typed errors."""

    def __init__(self, *, api_key: str, model: str, effort: str, timeout_s: float, meter: SpendMeter) -> None:
        self._client = anthropic.AsyncAnthropic(api_key=api_key or None, timeout=timeout_s, max_retries=2)
        self._model, self._effort, self._meter = model, effort, meter

    async def turn(self, system: str, tools: list[dict[str, Any]], messages: list[dict[str, Any]]) -> LLMTurn:
        self._meter.check()
        try:
            response = await self._client.beta.messages.create(
                model=self._model,
                max_tokens=16000,
                system=[{"type": "text", "text": system, "cache_control": {"type": "ephemeral"}}],
                tools=tools,
                messages=messages,
                output_config={"effort": self._effort},
                betas=["server-side-fallback-2026-07-01"],
                fallbacks="default",
            )
        except anthropic.APIConnectionError as exc:  # includes timeouts
            raise LLMUnavailable(f"connection: {exc}") from exc
        except anthropic.RateLimitError as exc:
            raise LLMUnavailable("rate limited") from exc
        except anthropic.APIStatusError as exc:
            raise LLMUnavailable(f"HTTP {exc.status_code}") from exc
        usage = {
            "input_tokens": response.usage.input_tokens,
            "output_tokens": response.usage.output_tokens,
            "cache_read_input_tokens": response.usage.cache_read_input_tokens or 0,
        }
        self._meter.add(usage)
        if response.stop_reason in ("refusal", "max_tokens"):
            raise LLMUnavailable(f"stop_reason={response.stop_reason}")
        calls = [ToolCall(b.id, b.name, dict(b.input)) for b in response.content if b.type == "tool_use"]
        text = "".join(b.text for b in response.content if b.type == "text")
        content = [b.model_dump(mode="json", exclude_none=True) for b in response.content]
        return LLMTurn(calls, text, response.stop_reason or "end_turn", content, usage)


def replay_match(request: str) -> str | None:
    """Replay only: a fixture may declare `match` words, so a demo request picks its recorded conversation."""
    low = request.lower()
    for path in sorted(FIXTURES.glob("*.json")):
        words = json.loads(path.read_text(encoding="utf-8")).get("match") or []
        if any(w in low for w in words):
            return path.stem
    return None


class ReplayLLM:
    """Plays back a recorded conversation (tests/fixtures/llm_replay/<scenario>.json).

    Each turn holds alternatives; the first whose `when` substring occurs in the latest tool results is used.
    That keeps tests deterministic while still letting the run react to what the tools returned.
    """

    def __init__(self, scenario: str) -> None:
        path = FIXTURES / f"{scenario}.json"
        if not path.exists():
            raise LLMUnavailable(f"no replay fixture for scenario {scenario!r}")
        self.scenario = scenario
        self._turns: list[list[dict[str, Any]]] = json.loads(path.read_text(encoding="utf-8"))["turns"]
        self._i = 0

    async def turn(self, system: str, tools: list[dict[str, Any]], messages: list[dict[str, Any]]) -> LLMTurn:
        if self._i >= len(self._turns):
            raise LLMUnavailable("replay exhausted")
        last = json.dumps(messages[-1]["content"], ensure_ascii=False) if messages else ""
        options = self._turns[self._i]
        chosen = next((o for o in options if o.get("when", "") in last), None)
        if chosen is None:
            raise LLMUnavailable(f"replay turn {self._i}: no alternative matches")
        self._i += 1
        calls = [
            ToolCall(f"toolu_{self._i}_{n}", c["name"], c["input"])
            for n, c in enumerate(chosen.get("tools", []))
        ]
        content: list[dict[str, Any]] = []
        if chosen.get("text"):
            content.append({"type": "text", "text": chosen["text"]})
        content += [{"type": "tool_use", "id": c.id, "name": c.name, "input": c.input} for c in calls]
        return LLMTurn(calls, chosen.get("text", ""), "tool_use" if calls else "end_turn", content)
