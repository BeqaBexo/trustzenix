"""Journal use cases (Journal spec §3, J1): create and edit a draft, submit, cancel. Every change writes a
journal event and the same event into the company's audit chain, in one transaction (a change without an event
is a bug, and a test checks it)."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime
from typing import Any

from sqlmodel import col, select
from sqlmodel.ext.asyncio.session import AsyncSession

from control_plane import clock, money
from control_plane.audit import chain
from control_plane.journal import schema as schemas
from control_plane.journal.domain.status import RequestEvent, RequestStatus, allowed, move
from control_plane.journal.models import (
    JournalOutbox,
    Request,
    RequestCounter,
    RequestEventRow,
    RequestLine,
    RequestRevision,
)
from control_plane.models import PlatformSetting, Tenant


@dataclass
class JournalError(Exception):
    code: str
    status: int = 422
    errors: dict[str, Any] | None = None


async def record(
    s: AsyncSession, req: Request, actor_type: str, actor_id: str | None, kind: str, data: dict[str, Any]
) -> None:
    """One journal event (append-only) and its copy in the audit chain."""
    s.add(
        RequestEventRow(
            tenant_id=req.tenant_id,
            request_id=req.id,  # type: ignore[arg-type]
            actor_type=actor_type,
            actor_id=actor_id,
            type=kind,
            data_json=data,
            text_key=f"jr.ev.{kind}",
        )
    )
    who = {"by": actor_id} if actor_id else {}  # the activity log names the person
    actor = "human" if actor_type == "user" else actor_type
    await chain.append(s, actor, f"journal.{kind}", {"request": req.number} | data | who)


async def next_number(s: AsyncSession, tenant_id: str) -> str:
    """A-112: per company, taken under a row lock so two drafts never share a number."""
    counter = (
        await s.exec(select(RequestCounter).where(RequestCounter.tenant_id == tenant_id).with_for_update())
    ).first()
    if counter is None:
        counter = RequestCounter(tenant_id=tenant_id, last_number=0)
        s.add(counter)
    counter.last_number += 1
    prefix = await s.get(PlatformSetting, "journal.number_prefix")
    return f"{(prefix.value if prefix else '') or 'A'}-{counter.last_number}"


def _columns(req: Request, fields: dict[str, Any]) -> None:
    """The request columns the list filters and sorts by, copied from its fields."""
    req.title = str(fields.get("title") or "").strip()[:120]
    req.purchase_mode = str(fields.get("purchase_mode") or "SHOW_ME")
    priority = str(fields.get("priority") or "2")
    req.priority = int(priority) if priority in {"1", "2", "3", "4"} else 2
    need_by = fields.get("need_by")
    req.need_by = date.fromisoformat(str(need_by)[:10]) if need_by else None
    watch = fields.get("watch_until") or fields.get("valid_until")
    req.watch_until = datetime.fromisoformat(str(watch)).replace(tzinfo=clock.TBILISI) if watch else None
    budget = fields.get("budget") or {}
    top = budget.get("to") if isinstance(budget, dict) else None
    top = top or fields.get("budget_total")
    try:
        req.budget_minor = money.to_minor(str(top).replace(",", ".")) if top not in (None, "") else None
    except ValueError:
        req.budget_minor = None
    req.currency = fields.get("currency") or ("GEL" if fields.get("budget_total") else None)


def _lines(lines: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [line for line in lines if any(v not in (None, "", [], {}) for v in line.values())]


async def create_draft(
    s: AsyncSession, tenant: Tenant, fields: dict[str, Any], lines: list[dict[str, Any]], user_id: str | None
) -> Request:
    if not tenant.profile_code:
        raise JournalError("no_industry", 404)
    req = Request(
        tenant_id=tenant.id,
        number=await next_number(s, tenant.id),
        profile_code=tenant.profile_code,
        title="",
        criteria_json={"request": fields, "lines": _lines(lines)},
        created_by=user_id,
    )
    _columns(req, fields)
    if not req.title:
        raise JournalError("invalid", errors={"request": {"title": "required"}})
    s.add(req)
    await s.flush()
    await _store_lines(s, req)
    await record(s, req, "user", user_id, "request_created", {"title": req.title})
    return req


async def _store_lines(s: AsyncSession, req: Request) -> None:
    for i, line in enumerate(req.criteria_json.get("lines", []), start=1):
        qty = line.get("quantity")
        run = schemas.parse_size_run(line["size_run"]) if line.get("size_run") else None
        total = sum(run.values()) if run else int(qty) if str(qty or "").isdigit() else 1
        s.add(
            RequestLine(
                tenant_id=req.tenant_id,
                request_id=req.id,  # type: ignore[arg-type]
                revision=req.revision,
                line_no=i,
                criteria_json=line,
                qty=max(total, 1),
                unit=line.get("unit"),
            )
        )


async def get(s: AsyncSession, request_id: int) -> Request:
    req = await s.get(Request, request_id)  # row-level security: another company's id is simply not found
    if req is None:
        raise JournalError("not_found", 404)
    return req


async def update_draft(
    s: AsyncSession, req: Request, fields: dict[str, Any], lines: list[dict[str, Any]], user_id: str | None
) -> Request:
    if req.status != RequestStatus.DRAFT:
        raise JournalError("not_a_draft", 409)
    before = req.criteria_json.get("request", {})
    changed = sorted(k for k in set(before) | set(fields) if before.get(k) != fields.get(k))
    req.criteria_json = {"request": fields, "lines": _lines(lines)}
    _columns(req, fields)
    req.updated_at = clock.now()
    old = (await s.exec(select(RequestLine).where(RequestLine.request_id == req.id))).all()
    for line in old:
        await s.delete(line)
    await s.flush()
    await _store_lines(s, req)
    if changed or len(lines) != len(before):
        await record(s, req, "user", user_id, "field_changed", {"fields": changed[:20]})
    return req


async def submit(s: AsyncSession, req: Request, user_id: str | None, today: date) -> Request:
    """Validates with the industry's schema from the database, then SUBMITTED + revision snapshot + event."""
    schema = await schemas.load(s, req.profile_code, req.tenant_id)
    fields = req.criteria_json.get("request", {})
    lines = req.criteria_json.get("lines", [])
    errors: dict[str, Any] = {}
    if e := schemas.validate(schema, "request", fields, today):
        errors["request"] = e
    if schema.scoped("line"):
        if not lines:
            errors["lines"] = {"_": "no_lines"}
        line_errors = {
            str(i): e
            for i, line in enumerate(lines, start=1)
            if (e := schemas.validate(schema, "line", line, today))
        }
        if line_errors:
            errors["lines"] = line_errors
    if errors:
        raise JournalError("invalid", errors=errors)
    req.status = move(RequestStatus(req.status), RequestEvent.SUBMIT)
    req.submitted_at = req.updated_at = clock.now()
    s.add(
        RequestRevision(
            tenant_id=req.tenant_id,
            request_id=req.id,
            revision=req.revision,
            criteria_json=req.criteria_json,
            created_by=user_id,
        )
    )  # type: ignore[arg-type]
    await record(s, req, "user", user_id, "request_submitted", {"revision": req.revision})
    s.add(
        JournalOutbox(
            tenant_id=req.tenant_id,
            topic="request_submitted",
            payload_json={"request_id": req.id, "revision": req.revision},
        )
    )
    return req


async def cancel(s: AsyncSession, req: Request, user_id: str | None, reason: str) -> Request:
    req.status = move(RequestStatus(req.status), RequestEvent.CANCEL)
    req.updated_at = clock.now()
    await record(s, req, "user", user_id, "cancelled", {"reason": reason[:300]})
    return req


async def events(s: AsyncSession, req: Request) -> list[RequestEventRow]:
    query = (
        select(RequestEventRow).where(RequestEventRow.request_id == req.id).order_by(col(RequestEventRow.id))
    )
    return list((await s.exec(query)).all())


async def listing(s: AsyncSession, status: str | None, q: str | None, limit: int = 50) -> list[Request]:
    query = select(Request)
    if status:
        query = query.where(Request.status == status)
    if q:
        like = f"%{q.strip()[:60]}%"
        query = query.where(col(Request.title).ilike(like) | col(Request.number).ilike(like))
    return list((await s.exec(query.order_by(col(Request.id).desc()).limit(limit))).all())


def view(req: Request, lines: list[RequestLine] | None = None) -> dict[str, Any]:
    return {
        "id": req.id,
        "number": req.number,
        "profile_code": req.profile_code,
        "title": req.title,
        "status": req.status,
        "next": [
            e.value
            for e in allowed(RequestStatus(req.status))
            if e in (RequestEvent.SUBMIT, RequestEvent.CANCEL)
        ],
        "revision": req.revision,
        "purchase_mode": req.purchase_mode,
        "priority": req.priority,
        "need_by": req.need_by,
        "watch_until": req.watch_until,
        "budget": None if req.budget_minor is None else str(money.to_major(req.budget_minor)),
        "currency": req.currency,
        "fields": req.criteria_json.get("request", {}),
        "lines": req.criteria_json.get("lines", []),
        "line_count": len(req.criteria_json.get("lines", [])),
        "created_by": req.created_by,
        "created_at": req.created_at,
        "updated_at": req.updated_at,
        "submitted_at": req.submitted_at,
    }
