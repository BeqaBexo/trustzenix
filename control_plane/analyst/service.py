"""The analyst's use cases (ADR-0028 §B).

1. Inside the search transaction, every new top candidate gets a rule-based assessment (pure, no network).
2. When an LLM is configured, the request goes to the `journal.assess` outbox. The worker reads the briefs in
   one short transaction, asks the model with no transaction open, and stores the answers in another.
   The model's recommendation can only make things safer (`domain.safer`). Any failure leaves the rule
   assessment in place, and that failure is audited.
3. Automatic purchases are queued only after the analysis, never for a candidate it says to SKIP.
"""

from __future__ import annotations

import logging
from decimal import Decimal
from typing import Any, Protocol

from sqlmodel import col, select
from sqlmodel.ext.asyncio.session import AsyncSession

from control_plane import clock, db, halt
from control_plane.agent.llm import LLMUnavailable
from control_plane.analyst import rules
from control_plane.analyst.domain import Assessment, Brief, Recommendation, safer
from control_plane.audit import chain
from control_plane.content import service as content
from control_plane.journal.models import Candidate, CandidateAssessment, JournalOutbox, Request
from control_plane.models import PlatformSetting

log = logging.getLogger("analyst")
TOPIC = "journal.assess"


class Analyst(Protocol):
    async def assess(self, brief: Brief) -> Assessment: ...


# ── settings (data) ────────────────────────────────────────────────────────────────────────────────
async def _value(s: AsyncSession, key: str, default: str) -> str:
    row = await s.get(PlatformSetting, f"analyst.{key}")
    return row.value.strip() if row and row.value.strip() else default


async def thresholds(s: AsyncSession) -> rules.Thresholds:
    d = rules.Thresholds()
    lists = await content.lists(s, "analyst")

    async def dec(key: str, default: Decimal) -> Decimal:
        return Decimal(await _value(s, key, str(default)))

    return rules.Thresholds(
        rating_good=await dec("rating_good", d.rating_good),
        rating_low=await dec("rating_low", d.rating_low),
        rating_skip=await dec("rating_skip", d.rating_skip),
        stock_low=int(await _value(s, "stock_low", str(d.stock_low))),
        discount_good=await dec("discount_good", d.discount_good),
        near_limit_pct=await dec("near_limit_pct", d.near_limit_pct),
        buy_from=int(await _value(s, "buy_from", str(d.buy_from))),
        skip_below=int(await _value(s, "skip_below", str(d.skip_below))),
        slow_words=tuple(lists.get("slow_words") or d.slow_words),
        none_words=tuple(lists.get("none_words") or d.none_words),
    )


async def llm_on(s: AsyncSession, analyst: Analyst | None) -> bool:
    return analyst is not None and await _value(s, "llm_enabled", "1") == "1"


# ── the brief ──────────────────────────────────────────────────────────────────────────────────────
def _wanted(req: Request, line_no: int) -> dict[str, Any]:
    lines = req.criteria_json.get("lines") or []
    if line_no and 0 < line_no <= len(lines):
        return dict(lines[line_no - 1])
    return dict(req.criteria_json.get("request") or {})


def _limit(wanted: dict[str, Any]) -> str | None:
    if wanted.get("max_unit_price") not in (None, ""):
        return str(wanted["max_unit_price"])
    budget = wanted.get("budget")
    return str(budget["to"]) if isinstance(budget, dict) and budget.get("to") not in (None, "") else None


def brief(req: Request, c: Candidate) -> Brief:
    snap = c.offer_snapshot_json
    attrs = dict(snap.get("attrs") or {})
    facts = attrs.pop("_facts", {}) or {}
    wanted = _wanted(req, c.line_no)
    qty = wanted.get("quantity")
    return Brief(
        candidate_id=c.id or 0,
        title=str(snap.get("title") or ""),
        price=str(Decimal(int(snap.get("price_minor") or 0)) / 100),
        currency=str(snap.get("currency") or ""),
        match_score=c.score,
        checks=list(c.match_json),
        wanted={k: v for k, v in wanted.items() if k not in ("reference", "notes", "client_ref")},
        attrs=attrs,
        facts=facts,
        limit=_limit(wanted),
        quantity=int(qty) if isinstance(qty, int | str) and str(qty).isdigit() else None,
    )


# ── storing ────────────────────────────────────────────────────────────────────────────────────────
async def store(s: AsyncSession, c: Candidate, a: Assessment, digest: str) -> CandidateAssessment:
    row = CandidateAssessment(
        tenant_id=c.tenant_id,
        candidate_id=c.id or 0,
        mode=a.mode,
        model=a.model,
        recommendation=a.recommendation.value,
        value_score=a.value_score,
        confidence=a.confidence,
        summary_json=a.summary,
        pros_json=a.pros,
        cons_json=a.cons,
        risks_json=a.risks,
        brief_hash=digest,
    )
    s.add(row)
    await chain.append(
        s,
        "agent",
        "analyst.assessed",
        {
            "candidate": c.id,
            "mode": a.mode,
            "model": a.model,
            "recommendation": a.recommendation.value,
            "score": a.value_score,
            "brief": digest[:16],
        },
    )
    return row


async def latest(s: AsyncSession, candidate_ids: list[int]) -> dict[int, CandidateAssessment]:
    """The newest assessment of each candidate (an LLM answer replaces the rules once it lands)."""
    if not candidate_ids:
        return {}
    rows = (
        await s.exec(
            select(CandidateAssessment)
            .where(col(CandidateAssessment.candidate_id).in_(candidate_ids))
            .order_by(col(CandidateAssessment.id))
        )
    ).all()
    return {r.candidate_id: r for r in rows}


async def vetoed(s: AsyncSession, candidate_id: int) -> bool:
    found = (await latest(s, [candidate_id])).get(candidate_id)
    return found is not None and found.recommendation == Recommendation.SKIP.value


async def _top(s: AsyncSession, req: Request) -> list[Candidate]:
    n = int(await _value(s, "top_n", "3"))
    rows = (
        await s.exec(
            select(Candidate)
            .where(
                Candidate.request_id == req.id,
                Candidate.revision == req.revision,
                Candidate.status == "NEW",
            )
            .order_by(col(Candidate.score).desc(), col(Candidate.id))
        )
    ).all()
    best: dict[int, list[Candidate]] = {}
    for c in rows:
        if len(best.setdefault(c.line_no, [])) < n:
            best[c.line_no].append(c)
    return [c for group in best.values() for c in group]


# ── 1. rules, inline ───────────────────────────────────────────────────────────────────────────────
async def assess_rules(s: AsyncSession, req: Request) -> int:
    """Every top candidate without an assessment gets one now; returns how many."""
    await s.flush()  # candidates just added need their ids
    top = await _top(s, req)
    have = await latest(s, [c.id for c in top if c.id is not None])
    t = await thresholds(s)
    done = 0
    for c in top:
        if c.id in have:
            continue
        b = brief(req, c)
        await store(s, c, rules.assess(b, t), b.digest())
        done += 1
    return done


async def reassess(s: AsyncSession, req: Request, candidate_ids: set[int]) -> int:
    """An offer changed (price, stock): its candidates get a fresh rule assessment."""
    t = await thresholds(s)
    done = 0
    for c in await _top(s, req):
        if c.id in candidate_ids:
            b = brief(req, c)
            await store(s, c, rules.assess(b, t), b.digest())
            done += 1
    return done


def queue(s: AsyncSession, req: Request) -> None:
    s.add(JournalOutbox(tenant_id=req.tenant_id, topic=TOPIC, payload_json={"request_id": req.id}))


# ── 2. the LLM, from the outbox ────────────────────────────────────────────────────────────────────
async def process_outbox(analyst: Analyst | None) -> int:
    """Claimed in one transaction, asked with none open, stored in another; then automatic purchases."""
    from control_plane.journal import agent  # the journal agent queues auto-buys; imported late (cycle)

    async with db.session_scope() as s:
        if await halt.stopped(s):
            return 0
        rows = (
            await s.exec(
                select(JournalOutbox)
                .where(JournalOutbox.topic == TOPIC, col(JournalOutbox.processed_at).is_(None))
                .order_by(col(JournalOutbox.id))
                .limit(10)
                .with_for_update(skip_locked=True)
            )
        ).all()
        work: list[tuple[int, list[Brief]]] = []
        for row in rows:
            row.attempts += 1
            row.processed_at = clock.now()
            req = await s.get(Request, row.payload_json.get("request_id"))
            if req is not None and req.id is not None:
                work.append((req.id, [brief(req, c) for c in await _top(s, req)]))
        use_llm = await llm_on(s, analyst)
    for request_id, briefs in work:
        answers: dict[int, Assessment] = {}
        if use_llm and analyst is not None:
            for b in briefs:
                try:
                    answers[b.candidate_id] = await analyst.assess(b)
                except LLMUnavailable as exc:
                    log.info("analyst LLM unavailable for candidate %s: %s", b.candidate_id, exc)
                    async with db.session_scope() as s:
                        await chain.append(
                            s, "agent", "analyst.llm_failed", {"candidate": b.candidate_id, "error": str(exc)}
                        )
                    break  # one failure: the rest keep their rule assessment this round
        async with db.session_scope() as s:
            req = await s.get(Request, request_id)
            if req is None:
                continue
            ruled = await latest(s, [b.candidate_id for b in briefs])
            for b in briefs:
                cand = await s.get(Candidate, b.candidate_id)
                answer = answers.get(b.candidate_id)
                if cand is None or answer is None:
                    continue
                base = ruled.get(b.candidate_id)
                if base is not None:
                    answer = safer(_as_assessment(base), answer)
                await store(s, cand, answer, b.digest())
            await agent.queue_auto_buy(s, req)
    return len(work)


def _as_assessment(row: CandidateAssessment) -> Assessment:
    return Assessment(
        row.mode, Recommendation(row.recommendation), row.value_score, row.confidence, row.summary_json,
        row.pros_json, row.cons_json, row.risks_json, row.model,
    )  # fmt: skip


def view(row: CandidateAssessment | None) -> dict[str, Any] | None:
    if row is None:
        return None
    return {
        "mode": row.mode,
        "model": row.model,
        "recommendation": row.recommendation,
        "value_score": row.value_score,
        "confidence": row.confidence,
        "summary": row.summary_json,
        "pros": row.pros_json,
        "cons": row.cons_json,
        "risks": row.risks_json,
        "at": row.created_at,
    }
