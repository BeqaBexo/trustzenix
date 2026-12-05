"""The journal agent (Journal spec §11, J4–J5): search the sources, compare every offer with the request's
criteria, keep the best candidates with their explanation, and keep watching when nothing fits yet.

How a field is compared with an offer is data (`field_definitions.match_mode`); offers carry their values
under the same field keys. Pure matching lives in domain/criteria.py; no LLM decides anything here.
"""

from __future__ import annotations

import asyncio
import logging
from datetime import UTC, datetime, timedelta
from decimal import Decimal, InvalidOperation
from typing import Any

from sqlmodel import col, select
from sqlmodel.ext.asyncio.session import AsyncSession

from control_plane import clock, db, halt, jobs
from control_plane.analyst import service as analyst
from control_plane.context import AppContext
from control_plane.journal import agent_settings, service
from control_plane.journal import schema as schemas
from control_plane.journal.domain.criteria import Check, Criterion, Mark, MatchResult, Mode, Range, match
from control_plane.journal.domain.status import RequestEvent, RequestStatus, move
from control_plane.journal.models import (
    Candidate,
    FieldDefinition,
    JournalOutbox,
    Request,
    RequestLine,
    SourceOffer,
)
from control_plane.models import PlatformSetting
from control_plane.money import to_major
from control_plane.sources import service as sources

log = logging.getLogger("journal.agent")
EXCLUDED_KEPT = 50  # excluded offers kept per line, with their reason (spec §11.2)


def _dec(v: Any) -> Decimal | None:
    try:
        return Decimal(str(v).replace(",", ".")) if v not in (None, "") else None
    except InvalidOperation:
        return None


def build(
    values: dict[str, Any], modes: dict[str, str | None], tri: set[str]
) -> tuple[list[Criterion], list[Range], dict[str, Any]]:
    """Criteria, numeric bounds and special checks (text, sizes, required yes) from a request or a line."""
    criteria: list[Criterion] = []
    ranges: list[Range] = []
    special: dict[str, Any] = {}
    for key, value in values.items():
        mode = modes.get(key)
        if value in (None, "", [], {}) or not mode:
            continue
        if mode == "set":
            if key in tri and isinstance(value, dict):
                criteria.append(Criterion(key, {str(k): Mode(m) for k, m in value.items()}))
            else:
                codes = value if isinstance(value, list) else [value]
                criteria.append(Criterion(key, {str(c): Mode.MUST for c in codes}))
        elif mode == "range" and isinstance(value, dict):
            ranges.append(Range(key, _dec(value.get("from")), _dec(value.get("to"))))
        elif mode == "max":
            ranges.append(Range(key, None, _dec(value)))
        elif mode == "require_true" and value is True:
            criteria.append(Criterion(key, {"YES": Mode.MUST}, unknown_ok=False))
        elif mode in ("text", "sizes"):
            special[key] = (mode, value)
    return criteria, ranges, special


def _special(key: str, mode: str, wanted: Any, offer: dict[str, Any]) -> Check:
    got = offer.get(key)
    if mode == "text":
        words = [w for w in str(wanted).lower().split() if len(w) >= 3]
        name = str(got or "").lower()
        ok = bool(name) and all(w in name for w in words)
        return Check(key, Mark.OK if ok else Mark.FAIL, str(got or "—"), str(wanted))
    run = schemas.parse_size_run(wanted) or {}
    have = {str(x) for x in (got or [])}
    missing = [size for size in run if size not in have]
    return Check(key, Mark.FAIL if missing else Mark.OK, ", ".join(sorted(have)) or "—", ", ".join(run))


def evaluate(
    values: dict[str, Any], modes: dict[str, str | None], tri: set[str], offer: dict[str, Any]
) -> MatchResult:
    criteria, ranges, special = build(values, modes, tri)
    base = match(criteria, ranges, offer)
    extra = [_special(k, m, v, offer) for k, (m, v) in special.items()]
    checks = base.checks + extra
    passed = base.passed and all(c.mark is not Mark.FAIL for c in extra)
    return MatchResult(passed, base.score if passed else 0, checks)


def _explain(result: MatchResult) -> list[dict[str, Any]]:
    return [
        {"field": c.field, "mark": c.mark.value, "value": c.value, "expected": c.expected}
        for c in result.checks
    ]


async def _setting(s: AsyncSession, key: str, default: int) -> int:
    row = await s.get(PlatformSetting, key)
    try:
        return int(row.value) if row and row.value.strip() else default
    except ValueError:
        return default


async def search(s: AsyncSession, req: Request) -> int:
    """One search for a request's current revision; returns how many candidates passed."""
    modes = {d.key: d.match_mode for d in (await s.exec(select(FieldDefinition))).all()}
    schema = await schemas.load(s, req.profile_code, req.tenant_id)
    tri = {f.key for f in schema.fields if f.tri_mode}
    sources_on = await agent_settings.enabled_sources(s, req.profile_code)  # the company's choice of sources
    query = select(SourceOffer).where(SourceOffer.profile_code == req.profile_code, SourceOffer.active)
    offers = [o for o in (await s.exec(query)).all() if o.source in sources_on]
    top_n = int(await agent_settings.value(s, "top_n", await _setting(s, "journal.top_n", 5)))
    known = {
        (c.line_no, c.source, c.external_ref)
        for c in (
            await s.exec(
                select(Candidate).where(Candidate.request_id == req.id, Candidate.revision == req.revision)
            )
        ).all()
    }
    lines = req.criteria_json.get("lines") or []
    targets = (
        [(i, line) for i, line in enumerate(lines, start=1)]
        if lines
        else [(0, req.criteria_json.get("request", {}))]
    )
    sources = sorted({o.source for o in offers})
    found = 0
    for line_no, values in targets:
        results = [(evaluate(values, modes, tri, o.attrs_json), o) for o in offers]
        passed = sorted([r for r in results if r[0].passed], key=lambda r: -r[0].score)[:top_n]
        excluded = [r for r in results if not r[0].passed][:EXCLUDED_KEPT]
        for result, offer in passed + excluded:
            if (line_no, offer.source, offer.external_ref) in known:
                continue
            s.add(
                Candidate(
                    tenant_id=req.tenant_id,
                    request_id=req.id,  # type: ignore[arg-type]
                    revision=req.revision,
                    line_no=line_no,
                    source=offer.source,
                    external_ref=offer.external_ref,
                    offer_snapshot_json={
                        "title": offer.title,
                        "price_minor": offer.price_minor,
                        "currency": offer.currency,
                        "attrs": offer.attrs_json,
                    },
                    score=result.score,
                    match_json=_explain(result),
                    status="NEW" if result.passed else "EXCLUDED",
                    reason=None if result.passed else result.reason,
                )
            )
            found += 1 if result.passed else 0
        if passed and line_no:
            line = (
                await s.exec(
                    select(RequestLine).where(
                        RequestLine.request_id == req.id,
                        RequestLine.line_no == line_no,
                        RequestLine.revision == req.revision,
                    )
                )
            ).first()
            if line and line.status == "OPEN":
                line.status = "FOUND"
        await service.record(
            s,
            req,
            "agent",
            None,
            "source_result",
            {"line": line_no, "sources": ", ".join(sources), "total": len(offers), "fit": len(passed)},
        )
    return found


async def run_search(s: AsyncSession, req: Request) -> None:
    """SUBMITTED → SEARCHING → CANDIDATES_READY, or WATCHING when nothing fits yet (spec §11.1)."""
    req.status = move(RequestStatus(req.status), RequestEvent.START_SEARCH)
    await service.record(s, req, "agent", None, "search_started", {"revision": req.revision})
    found = await search(s, req)
    if found:
        req.status = move(RequestStatus(req.status), RequestEvent.FOUND)
        best = max((c.score for c in (await _candidates(s, req, "NEW"))), default=0)
        await service.record(s, req, "agent", None, "candidates_ready", {"count": found, "best": best})
        await notify(s, req, "candidates_ready", count=str(found))
        await after_found(s, req)
    else:
        req.status = move(RequestStatus(req.status), RequestEvent.NOTHING_FOUND)
        until = req.watch_until.date().isoformat() if req.watch_until else ""
        await service.record(s, req, "agent", None, "watching_started", {"until": until})
    req.updated_at = clock.now()


async def _candidates(s: AsyncSession, req: Request, status: str | None = None) -> list[Candidate]:
    query = select(Candidate).where(Candidate.request_id == req.id, Candidate.revision == req.revision)
    if status:
        query = query.where(Candidate.status == status)
    return list((await s.exec(query.order_by(col(Candidate.score).desc(), col(Candidate.id)))).all())


async def watch(s: AsyncSession, req: Request, now: datetime) -> None:
    """A WATCHING request: expire after its date, else search again; a new fit wakes it up (§11.1.7)."""
    if req.watch_until and req.watch_until <= now:
        req.status = move(RequestStatus(req.status), RequestEvent.EXPIRE)
        await service.record(s, req, "system", None, "expired", {})
        await notify(s, req, "request_expired")
        return
    if await search(s, req):
        req.status = move(RequestStatus(req.status), RequestEvent.WATCH_HIT)
        await service.record(s, req, "agent", None, "watch_hit", {})
        await notify(s, req, "watch_hit")
        await after_found(s, req)
    req.updated_at = now


def _llm_analyst() -> analyst.Analyst | None:
    from control_plane.context import get_context

    try:
        return get_context().analyst
    except RuntimeError:  # no application context (unit tests of the agent alone)
        return None


async def after_found(s: AsyncSession, req: Request) -> None:
    """New fits: the rules assess them now; the LLM (if any) after this transaction, then auto-buy."""
    assessed = await analyst.assess_rules(s, req)
    if assessed:
        await service.record(s, req, "agent", None, "analysis_ready", {"count": assessed, "mode": "rules"})
    if await analyst.llm_on(s, _llm_analyst()):
        analyst.queue(s, req)  # its worker queues the automatic purchase once the model has answered
    else:
        await queue_auto_buy(s, req)


async def queue_auto_buy(s: AsyncSession, req: Request) -> int:
    """AUTO_BUY requests of a company that allows it: the best fitting candidate of each line goes to
    the Guard (through the outbox, after this transaction; the agent never pays, ADR-0024 §1).
    Returns how many."""
    if req.purchase_mode != "AUTO_BUY" or not await agent_settings.value(s, "auto_buy_enabled", False):
        return 0
    if await halt.stopped(s):
        return 0
    strict = bool(await agent_settings.value(s, "require_all_must", True))
    best: dict[int, Candidate] = {}
    for c in await _candidates(s, req, "NEW"):  # highest score first
        unsure = any(chk.get("mark") == "?" for chk in c.match_json)
        if c.line_no in best or (strict and unsure):
            continue
        if c.id is not None and await analyst.vetoed(s, c.id):  # the analysis said SKIP: a person decides
            await service.record(
                s, req, "agent", None, "auto_buy_vetoed", {"line": c.line_no, "offer": c.external_ref}
            )
            continue
        best[c.line_no] = c
    queued = 0
    for c in sorted(best.values(), key=lambda x: x.line_no):  # the journal's order, deterministic
        if await _already_queued(s, c):  # a re-check never sends the same candidate to the Guard twice
            continue
        s.add(
            JournalOutbox(
                tenant_id=req.tenant_id, topic="guard.auto_buy", payload_json={"candidate_id": c.id}
            )
        )
        queued += 1
    return queued


async def _already_queued(s: AsyncSession, c: Candidate) -> bool:
    found = await s.exec(
        select(JournalOutbox.id).where(
            JournalOutbox.topic == "guard.auto_buy",
            col(JournalOutbox.payload_json)["candidate_id"].astext == str(c.id),
        )
    )
    return found.first() is not None


async def notify(s: AsyncSession, req: Request, event: str, **values: str) -> None:
    """Tell the company's recipients (SMS / e-mail per event, ADR-0023 item 7); texts are data."""
    from control_plane.context import get_context
    from control_plane.notify import templates
    from control_plane.notify.notifier import Notifier

    template = await templates.message(s, event)
    text = template.format(number=req.number, title=req.title, **values)
    try:
        await Notifier(get_context().settings).notify(s, event, text)
    except RuntimeError:  # no application context (unit tests of the agent alone)
        log.debug("no context for notifications")


# ── workers (one company at a time, row locks so two workers never take the same work) ─────────────
async def process_outbox() -> int:
    """Submitted requests of the current company → their first search, within seconds (spec §11.1)."""
    done = 0
    async with db.session_scope() as s:
        if await halt.stopped(s):  # the kill switch: submitted requests wait, untouched, until resumed
            return 0
        rows = (
            await s.exec(
                select(JournalOutbox)
                .where(JournalOutbox.topic == "request_submitted", col(JournalOutbox.processed_at).is_(None))
                .order_by(col(JournalOutbox.id))
                .limit(20)
                .with_for_update(skip_locked=True)
            )
        ).all()
        queue = []
        for row in rows:
            req = await s.get(Request, row.payload_json.get("request_id"))
            row.attempts += 1
            row.processed_at = clock.now()
            if req is not None and req.status == RequestStatus.SUBMITTED:
                queue.append(req)
        queue.sort(
            key=lambda r: (-r.priority, r.created_at, r.id)
        )  # the user's rule: urgent first, then oldest
        for req in queue:
            await run_search(s, req)
            done += 1
    return done


OPEN_FOR_CHANGES = (RequestStatus.CANDIDATES_READY, RequestStatus.WATCHING)


async def process_changes() -> int:
    """Offers that appeared or changed (ADR-0028 §C): watched requests look again at once; candidates built
    on a changed offer are checked again against the request and re-assessed. A price above the limit simply
    fails the check, and the candidate is excluded with its reason."""
    async with db.session_scope() as s:
        if await halt.stopped(s):
            return 0
        rows = (
            await s.exec(
                select(JournalOutbox)
                .where(JournalOutbox.topic == sources.CHANGES, col(JournalOutbox.processed_at).is_(None))
                .order_by(col(JournalOutbox.id))
                .limit(20)
                .with_for_update(skip_locked=True)
            )
        ).all()
        if not rows:
            return 0
        changed: set[tuple[str, str]] = set()
        for row in rows:
            row.attempts += 1
            row.processed_at = clock.now()
            changed |= {(row.payload_json["source"], ref) for ref in row.payload_json.get("refs", [])}
        requests = (
            await s.exec(select(Request).where(col(Request.status).in_(OPEN_FOR_CHANGES)).with_for_update())
        ).all()
        now = clock.now()
        for req in sorted(requests, key=lambda r: (-r.priority, r.created_at, r.id)):
            if req.status == RequestStatus.WATCHING:
                await watch(s, req, now)
            else:
                await _recheck(s, req, changed)
        return len(rows)


async def _recheck(s: AsyncSession, req: Request, changed: set[tuple[str, str]]) -> None:
    hit = [c for c in await _candidates(s, req, "NEW") if (c.source, c.external_ref) in changed]
    if not hit:
        return
    modes = {d.key: d.match_mode for d in (await s.exec(select(FieldDefinition))).all()}
    schema = await schemas.load(s, req.profile_code, req.tenant_id)
    tri = {f.key for f in schema.fields if f.tri_mode}
    for c in hit:
        offer = (
            await s.exec(
                select(SourceOffer).where(
                    SourceOffer.source == c.source, SourceOffer.external_ref == c.external_ref
                )
            )
        ).first()
        before = int(c.offer_snapshot_json.get("price_minor") or 0)
        if offer is None or not offer.active:
            c.status, c.reason = "EXCLUDED", "gone"
        else:
            values = analyst.brief(req, c).wanted
            result = evaluate(values, modes, tri, offer.attrs_json)
            c.offer_snapshot_json = c.offer_snapshot_json | {
                "title": offer.title, "price_minor": offer.price_minor, "attrs": offer.attrs_json,
            }  # fmt: skip
            c.score, c.match_json = result.score, _explain(result)
            if not result.passed:
                c.status, c.reason = "EXCLUDED", result.reason
        after = int(c.offer_snapshot_json.get("price_minor") or 0)
        await service.record(
            s, req, "agent", None, "offer_changed",
            {"offer": c.external_ref, "from": str(to_major(before)), "to": str(to_major(after)),
             "status": c.status},
        )  # fmt: skip
    await analyst.reassess(s, req, {c.id for c in hit if c.status == "NEW" and c.id is not None})
    await queue_auto_buy(s, req)


async def process_watching() -> int:
    """WATCHING requests whose company interval has passed look again (ADR-0028 §C)."""
    now = clock.now()
    async with db.session_scope() as s:
        if await halt.stopped(s):
            return 0
        rows = (
            await s.exec(
                select(Request)
                .where(Request.status == RequestStatus.WATCHING)
                .with_for_update(skip_locked=True)
            )
        ).all()
        every = timedelta(minutes=int(await agent_settings.value(s, "watch_interval_min", 30)))
        due = [r for r in rows if (r.watch_until and r.watch_until <= now) or r.updated_at + every <= now]
        for req in sorted(due, key=lambda r: (-r.priority, r.created_at, r.id)):
            await watch(s, req, now)  # the company's own interval (Settings → Automation); expiry at once
        return len(due)


async def run_forever(ctx: AppContext | None = None) -> None:
    """Background loop: the outbox every few seconds, WATCHING requests on their own interval (both data).
    Connected live sources are asked first (ADR-0025), outside any transaction, so the search reads the DB."""
    last_watch = datetime.min.replace(tzinfo=UTC)
    while True:
        try:
            if ctx is not None:
                await jobs.each_tenant(lambda: sources.collect(ctx), "live sources")
            await jobs.each_tenant(process_outbox, "journal outbox")
            await jobs.each_tenant(process_changes, "offer changes")
            await jobs.each_tenant(lambda: analyst.process_outbox(ctx.analyst if ctx else None), "analyst")
            async with db.session_scope() as s:
                outbox_s = await _setting(s, "journal.outbox_interval_s", 2)
                watch_s = await _setting(s, "journal.watch_interval_s", 60)
            if (clock.now() - last_watch).total_seconds() >= watch_s:
                await jobs.each_tenant(process_watching, "journal watch")
                last_watch = clock.now()
        except Exception:  # the loop never dies; the next round tries again
            log.exception("journal agent round failed")
            outbox_s = 5
        await asyncio.sleep(max(1, outbox_s))
