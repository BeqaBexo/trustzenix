"""Journal API (Journal spec §13, phases J1–J2): the list, the form schema from the database, drafts, submit,
cancel and the timeline. Every route acts inside the current company (row-level security)."""

from __future__ import annotations

import csv
import json
from typing import Any

from fastapi import APIRouter, Depends, Query, Response, UploadFile
from fastapi.encoders import jsonable_encoder
from pydantic import BaseModel, ConfigDict, Field, field_validator
from sqlalchemy import text
from sqlmodel import col, select

from control_plane import clock, db, money, tenancy
from control_plane.analyst import service as analyst
from control_plane.content import service as content
from control_plane.context import get_context
from control_plane.errors import AppError
from control_plane.journal import agent_settings, fields, importer, imports, service
from control_plane.journal import schema as schemas
from control_plane.journal.models import Candidate, Request
from control_plane.models import Tenant
from control_plane.security import (
    CurrentPrincipal,
    Operator,
    Principal,
    ensure_step_up,
    idempotency_key,
    idempotent,
)
from control_plane.sources import service as sources
from control_plane.sources.domain import SourceError

router = APIRouter(tags=["journal"], dependencies=[Operator])


class DraftIn(BaseModel):
    fields: dict[str, Any] = Field(default_factory=dict, max_length=60)
    lines: list[dict[str, Any]] = Field(default_factory=list, max_length=2000)


class CancelIn(BaseModel):
    reason: str = Field(default="", max_length=300)


def _fail(exc: service.JournalError) -> AppError:
    return AppError(exc.status, exc.code, "the journal refused this", errors=exc.errors or {})


async def _tenant(s: Any) -> Tenant:
    tenant = await s.get(Tenant, tenancy.require())
    if tenant is None:
        raise AppError(404, "tenant_not_found", "no company")
    return tenant


def _spec_view(f: schemas.FieldSpec) -> dict[str, Any]:
    return {
        "key": f.key,
        "type": f.type,
        "scope": f.scope,
        "required": f.required,
        "tri_mode": f.tri_mode,
        "dictionary": f.dictionary_kind,
        "step": f.step,
        "min": f.min_value,
        "max": f.max_value,
        "max_length": f.max_length,
        "default": f.default,
        "label": f.labels,
        "hint": f.hints,
        "placeholder": f.placeholders,
    }


@router.get("/journal/schema")
async def journal_schema() -> dict[str, Any]:
    async with db.session_scope() as s:
        tenant = await _tenant(s)
        if not tenant.profile_code:
            raise AppError(404, "no_industry", "this company has no industry profile yet")
        schema = await schemas.load(s, tenant.profile_code, tenant.id)
    return {
        "profile_code": schema.profile_code,
        "fields": [_spec_view(f) for f in schema.fields if f.visible],
        "options": schema.options,
    }


@router.get("/journal/content")
async def journal_content() -> dict[str, Any]:
    """The journal list's texts, status views, groups, tunables (ADR-0026); loaded once per visit."""
    async with db.session_scope() as s:
        settings = await content.settings(s, "journal")
        if "page_size" not in settings:  # fail closed: an unconfigured screen says so instead of guessing
            raise AppError(503, "content_missing", "journal settings are not in the database")
        return {
            "texts": await content.texts(s, "journal") | await content.texts(s, "analyst"),
            "statuses": await content.statuses(s),
            "groups": await content.groups(s),
            "settings": settings,
        }


@router.get("/journal")
async def journal_list(
    status: str | None = Query(default=None, max_length=30),
    q: str | None = Query(default=None, max_length=60),
) -> dict[str, Any]:
    async with db.session_scope() as s:
        rows = await service.listing(s, status, q)
    return {"items": [service.view(r) for r in rows]}


@router.post("/requests")
async def create_request(body: DraftIn, who: Principal = CurrentPrincipal) -> dict[str, Any]:
    try:
        async with db.session_scope() as s:
            req = await service.create_draft(s, await _tenant(s), body.fields, body.lines, who.user_id)
            return service.view(req)
    except service.JournalError as exc:
        raise _fail(exc) from exc


@router.get("/requests/{request_id}")
async def get_request(request_id: int) -> dict[str, Any]:
    try:
        async with db.session_scope() as s:
            req = await service.get(s, request_id)
            return service.view(req)
    except service.JournalError as exc:
        raise _fail(exc) from exc


@router.patch("/requests/{request_id}")
async def update_request(request_id: int, body: DraftIn, who: Principal = CurrentPrincipal) -> dict[str, Any]:
    try:
        async with db.session_scope() as s:
            req = await service.update_draft(
                s, await service.get(s, request_id), body.fields, body.lines, who.user_id
            )
            return service.view(req)
    except service.JournalError as exc:
        raise _fail(exc) from exc


@router.post("/requests/{request_id}/submit")
async def submit_request(
    request_id: int, who: Principal = CurrentPrincipal, key: str = Depends(idempotency_key)
) -> dict[str, Any]:
    async def handler() -> dict[str, Any]:
        try:
            async with db.session_scope() as s:
                req = await service.submit(
                    s, await service.get(s, request_id), who.user_id, clock.local(clock.now()).date()
                )
                return jsonable_encoder(service.view(req))  # stored and replayed byte-for-byte
        except service.JournalError as exc:
            raise _fail(exc) from exc

    return await idempotent(key, f"journal-submit:{request_id}", {}, handler)


@router.post("/requests/{request_id}/cancel")
async def cancel_request(
    request_id: int, body: CancelIn, who: Principal = CurrentPrincipal
) -> dict[str, Any]:
    from control_plane.journal.domain.status import IllegalRequestMove

    try:
        async with db.session_scope() as s:
            req = await service.cancel(s, await service.get(s, request_id), who.user_id, body.reason)
            return service.view(req)
    except service.JournalError as exc:
        raise _fail(exc) from exc
    except IllegalRequestMove as exc:
        raise AppError(409, "not_allowed_now", str(exc)) from exc


@router.get("/requests/{request_id}/events")
async def request_events(request_id: int) -> dict[str, Any]:
    try:
        async with db.session_scope() as s:
            req = await service.get(s, request_id)
            rows = await service.events(s, req)
    except service.JournalError as exc:
        raise _fail(exc) from exc
    return {
        "items": [
            {
                "ts": e.ts,
                "actor_type": e.actor_type,
                "actor_id": e.actor_id,
                "type": e.type,
                "data": e.data_json,
                "text_key": e.text_key,
            }
            for e in rows
        ]
    }


# ── field templates (ADR-0023 item 2) ────────────────────────────────────────────────────────────────
class FieldConfigIn(BaseModel):
    visible: bool | None = None
    required: bool | None = None
    hint_ka: str | None = Field(default=None, max_length=200)
    hint_en: str | None = Field(default=None, max_length=200)


class SuggestIn(BaseModel):
    text: str = Field(min_length=1, max_length=80)


class FieldAddIn(BaseModel):
    field_key: str | None = Field(default=None, max_length=60)
    definition: dict[str, Any] | None = None
    scope: str = Field(default="request", pattern="^(request|line)$")
    step: int | None = Field(default=None, ge=1, le=12)
    required: bool = False


def _field_fail(exc: fields.FieldError) -> AppError:
    return AppError(exc.status, exc.code, "the field change was refused")


@router.get("/journal/fields")
async def list_fields() -> dict[str, Any]:
    try:
        async with db.session_scope() as s:
            return await fields.listing(s, await _tenant(s))
    except fields.FieldError as exc:
        raise _field_fail(exc) from exc


@router.post("/journal/fields/suggest")
async def suggest_fields(body: SuggestIn) -> dict[str, Any]:
    async with db.session_scope() as s:
        tenant = await _tenant(s)
        return {"items": await fields.suggest(s, tenant.profile_code or "", tenant.id, body.text)}


@router.post("/journal/fields")
async def add_field(body: FieldAddIn, who: Principal = CurrentPrincipal) -> dict[str, Any]:
    try:
        async with db.session_scope() as s:
            key = await fields.add(s, await _tenant(s), body.model_dump(), who.user_id)
    except fields.FieldError as exc:
        raise _field_fail(exc) from exc
    return {"ok": True, "key": key}


@router.put("/journal/fields/{key}")
async def configure_field(key: str, body: FieldConfigIn, who: Principal = CurrentPrincipal) -> dict[str, Any]:
    try:
        async with db.session_scope() as s:
            await fields.configure(s, await _tenant(s), key, body.model_dump(exclude_none=True), who.user_id)
    except fields.FieldError as exc:
        raise _field_fail(exc) from exc
    return {"ok": True}


@router.delete("/journal/fields/{key}")
async def remove_field(key: str, who: Principal = CurrentPrincipal) -> dict[str, Any]:
    try:
        async with db.session_scope() as s:
            await fields.remove(s, await _tenant(s), key, who.user_id)
    except fields.FieldError as exc:
        raise _field_fail(exc) from exc
    return {"ok": True}


# ── Excel / CSV import (Journal spec §10) ────────────────────────────────────────────────────────────
class MappingIn(BaseModel):
    mapping: dict[str, str | None] = Field(max_length=200)


class FixIn(BaseModel):
    edits: dict[str, Any] = Field(min_length=1, max_length=60)


class CommitIn(BaseModel):
    fields: dict[str, Any] = Field(
        default_factory=dict, max_length=60
    )  # the request header for line industries
    submit: bool = False


def _import_fail(exc: importer.ImportError_) -> AppError:
    status = 404 if exc.code == "not_found" else 409 if exc.code == "already_committed" else 422
    return AppError(status, exc.code, "the import was refused")


@router.get("/imports/template")
async def import_template(lang: str = Query(default="ka", pattern="^(ka|en)$")) -> Response:
    async with db.session_scope() as s:
        tenant = await _tenant(s)
        if not tenant.profile_code:
            raise AppError(404, "no_industry", "this company has no industry profile yet")
        schema = await schemas.load(s, tenant.profile_code, tenant.id)
    data = importer.template(schema, imports.scope_of(schema), lang)
    name = f"TrustZenix-{tenant.profile_code}-template.xlsx"
    return Response(
        data,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": f'attachment; filename="{name}"'},
    )


@router.post("/imports")
async def import_upload(file: UploadFile, who: Principal = CurrentPrincipal) -> dict[str, Any]:
    data = await file.read(importer.MAX_BYTES + 1)
    try:
        async with db.session_scope() as s:
            return await imports.upload(s, await _tenant(s), file.filename or "file", data, who.user_id)
    except importer.ImportError_ as exc:
        raise _import_fail(exc) from exc
    except (UnicodeDecodeError, csv.Error) as exc:
        raise AppError(422, "unreadable", "the file could not be read") from exc


@router.get("/imports/{batch_id}")
async def import_get(batch_id: int, only_errors: bool = False) -> dict[str, Any]:
    try:
        async with db.session_scope() as s:
            batch = await imports.get(s, batch_id)
            rows = await imports.rows(s, batch, only_errors)
            return {"batch": imports.view(batch), "rows": [imports.row_view(r) for r in rows]}
    except importer.ImportError_ as exc:
        raise _import_fail(exc) from exc


@router.put("/imports/{batch_id}/mapping")
async def import_mapping(batch_id: int, body: MappingIn) -> dict[str, Any]:
    try:
        async with db.session_scope() as s:
            batch = await imports.get(s, batch_id)
            await imports.remap(s, batch, body.mapping)
            return {"batch": imports.view(batch)}
    except importer.ImportError_ as exc:
        raise _import_fail(exc) from exc


@router.patch("/imports/{batch_id}/rows/{row_no}")
async def import_fix(batch_id: int, row_no: int, body: FixIn) -> dict[str, Any]:
    try:
        async with db.session_scope() as s:
            batch = await imports.get(s, batch_id)
            row = await imports.fix(s, batch, row_no, body.edits)
            return {"batch": imports.view(batch), "row": imports.row_view(row)}
    except importer.ImportError_ as exc:
        raise _import_fail(exc) from exc


@router.post("/imports/{batch_id}/commit")
async def import_commit(batch_id: int, body: CommitIn, who: Principal = CurrentPrincipal) -> dict[str, Any]:
    try:
        async with db.session_scope() as s:
            batch = await imports.get(s, batch_id)
            ids = await imports.commit(s, await _tenant(s), batch, body.fields, body.submit, who.user_id)
            return {"batch": imports.view(batch), "request_ids": ids}
    except importer.ImportError_ as exc:
        raise _import_fail(exc) from exc
    except service.JournalError as exc:
        raise _fail(exc) from exc


# ── candidates (Journal spec §11) ────────────────────────────────────────────────────────────────────
class RejectIn(BaseModel):
    reason: str = Field(default="", max_length=300)


def _candidate_view(c: Candidate) -> dict[str, Any]:
    return {
        "id": c.id,
        "line_no": c.line_no,
        "source": c.source,
        "external_ref": c.external_ref,
        "offer": c.offer_snapshot_json,
        "score": c.score,
        "checks": c.match_json,
        "status": c.status,
        "reason": c.reason,
        "found_at": c.found_at,
    }


@router.get("/requests/{request_id}/candidates")
async def request_candidates(request_id: int) -> dict[str, Any]:
    try:
        async with db.session_scope() as s:
            req = await service.get(s, request_id)
            rows = (
                await s.exec(
                    select(Candidate)
                    .where(Candidate.request_id == req.id, Candidate.revision == req.revision)
                    .order_by(col(Candidate.line_no), col(Candidate.score).desc(), col(Candidate.id))
                )
            ).all()
            notes = await analyst.latest(s, [c.id for c in rows if c.id is not None])
    except service.JournalError as exc:
        raise _fail(exc) from exc
    items = [_candidate_view(c) | {"analysis": analyst.view(notes.get(c.id or 0))} for c in rows]
    return {"items": items}


async def _decide(candidate_id: int, status: str, reason: str, user_id: str | None) -> dict[str, Any]:
    async with db.session_scope() as s:
        c = await s.get(Candidate, candidate_id)  # row-level security: another company's is not found
        if c is None or c.status not in ("NEW", "SELECTED", "REJECTED"):
            raise AppError(404, "not_found", "no such candidate")
        req = await service.get(s, c.request_id)
        c.status = status
        c.reason = reason[:300] or None
        kind = "candidate_selected" if status == "SELECTED" else "candidate_rejected"
        await service.record(
            s,
            req,
            "user",
            user_id,
            kind,
            {"ref": c.external_ref, "title": c.offer_snapshot_json.get("title", ""), "reason": reason[:300]},
        )
        return _candidate_view(c)


@router.post("/candidates/{candidate_id}/select")
async def select_candidate(candidate_id: int, who: Principal = CurrentPrincipal) -> dict[str, Any]:
    """The person's choice; the purchase through the Guard comes with the payment phase (ADR-0023 item 9)."""
    return await _decide(candidate_id, "SELECTED", "", who.user_id)


@router.post("/candidates/{candidate_id}/reject")
async def reject_candidate(
    candidate_id: int, body: RejectIn, who: Principal = CurrentPrincipal
) -> dict[str, Any]:
    return await _decide(candidate_id, "REJECTED", body.reason, who.user_id)


# ── industry overview (ADR-0023 item 5) ──────────────────────────────────────────────────────────────
@router.get("/journal/overview")
async def journal_overview() -> dict[str, Any]:
    """What the agent does in this company: requests by status, candidates, open budgets, recent events."""
    async with db.session_scope() as s:
        by_status = dict(
            (await s.execute(text("SELECT status, count(*) FROM requests GROUP BY status"))).all()
        )
        cands = dict((await s.execute(text("SELECT status, count(*) FROM candidates GROUP BY status"))).all())
        budgets = (
            await s.execute(
                text(
                    "SELECT currency, coalesce(sum(budget_minor), 0) FROM requests "
                    "WHERE budget_minor IS NOT NULL "
                    "AND status NOT IN ('FULFILLED', 'EXPIRED', 'CANCELLED', 'DRAFT') GROUP BY currency"
                )
            )
        ).all()
        active = (
            await s.exec(
                select(Request)
                .where(
                    col(Request.status).in_(
                        ["SUBMITTED", "SEARCHING", "WATCHING", "CANDIDATES_READY", "PURCHASING"]
                    )
                )
                .order_by(col(Request.priority).desc(), col(Request.created_at))
                .limit(5)
            )
        ).all()
        recent = (
            await s.execute(
                text(
                    "SELECT e.ts, e.actor_type, e.type, e.data_json, e.text_key, r.number, r.id "
                    "FROM request_events e "
                    "JOIN requests r ON r.id = e.request_id ORDER BY e.id DESC LIMIT 6"
                )
            )
        ).all()
        last_search = (
            await s.execute(text("SELECT max(ts) FROM request_events WHERE actor_type = 'agent'"))
        ).scalar_one_or_none()
    return {
        "requests": by_status,
        "candidates": cands,
        "open_budgets": [{"currency": c or "GEL", "amount": str(money.to_major(int(a)))} for c, a in budgets],
        "active": [service.view(r) for r in active],
        "recent": [
            {
                "ts": ts,
                "actor_type": actor,
                "type": kind,
                "data": data,
                "text_key": key,
                "number": number,
                "request_id": rid,
            }
            for ts, actor, kind, data, key, number, rid in recent
        ],
        "last_agent_activity": last_search,
    }


# ── AI-agent settings (ADR-0023 item 6) ──────────────────────────────────────────────────────────────
class AdapterIn(BaseModel):
    enabled: bool


class AgentSettingsIn(BaseModel):
    changes: dict[str, Any] = Field(min_length=1, max_length=40)


async def _agent_view(s: Any, tenant: Tenant) -> dict[str, Any]:
    version, current, defs = await agent_settings.values(s)
    adapters = await sources.view(s, tenant.profile_code or "")
    return agent_settings.view(version, current, defs) | {"adapters": adapters}


@router.get("/agent/settings")
async def get_agent_settings() -> dict[str, Any]:
    async with db.session_scope() as s:
        return await _agent_view(s, await _tenant(s))


@router.put("/agent/settings")
async def save_agent_settings(body: AgentSettingsIn, who: Principal = CurrentPrincipal) -> dict[str, Any]:
    ensure_step_up(who)  # how the agent buys and approves is a sensitive change
    try:
        async with db.session_scope() as s:
            tenant = await _tenant(s)
            await agent_settings.save(s, tenant, body.changes, who.user_id)
            return await _agent_view(s, tenant)
    except agent_settings.AgentSettingsError as exc:
        raise AppError(
            422, "invalid_settings", "the agent settings were not saved", errors=exc.errors
        ) from exc


@router.put("/agent/adapters/{code}")
async def set_agent_adapter(code: str, body: AdapterIn, who: Principal = CurrentPrincipal) -> dict[str, Any]:
    try:
        async with db.session_scope() as s:
            tenant = await _tenant(s)
            await agent_settings.set_adapter(s, tenant, code, body.enabled, who.user_id)
            return await _agent_view(s, tenant)
    except agent_settings.AgentSettingsError as exc:
        if exc.errors and exc.errors[0].get("code") == "needs_connection":
            raise AppError(409, "needs_connection", "connect this source first") from exc
        raise AppError(404, "unknown_adapter", "no such source for this industry") from exc


# ── live source connections (ADR-0025): secrets are write-only, every change needs the second factor ──
class ConnectionIn(BaseModel):
    environment: str = Field(min_length=2, max_length=20, pattern=r"^[a-z]+$")
    values: dict[str, str] = Field(default_factory=dict, max_length=8)

    @field_validator("values")
    @classmethod
    def _bounded(cls, v: dict[str, str]) -> dict[str, str]:
        if any(len(k) > 40 or len(x) > 512 for k, x in v.items()):
            raise ValueError("value too long")
        return v


def _source_error(exc: SourceError) -> AppError:
    status = 422 if exc.code in ("invalid_settings", "needs_credentials") else 502
    return AppError(status, f"source_{exc.code}", "the source did not accept the connection")


async def _view_now() -> dict[str, Any]:
    async with db.session_scope() as s:
        return jsonable_encoder(await _agent_view(s, await _tenant(s)))


@router.put("/agent/adapters/{code}/connection")
async def connect_source(code: str, body: ConnectionIn, who: Principal = CurrentPrincipal) -> dict[str, Any]:
    ensure_step_up(who)  # keys that let the agent read outside data are a sensitive change
    try:
        await sources.connect(get_context(), code, body.environment, body.values, who.user_id)
    except SourceError as exc:
        raise _source_error(exc) from exc
    return await _view_now()


@router.post("/agent/adapters/{code}/test")
async def check_source(code: str, who: Principal = CurrentPrincipal) -> dict[str, Any]:
    try:
        await sources.test(get_context(), code, who.user_id)
    except SourceError as exc:
        if exc.code in ("invalid_settings", "needs_credentials"):
            raise _source_error(exc) from exc  # nothing to test; otherwise the outcome is in the view
    return await _view_now()


@router.delete("/agent/adapters/{code}/connection")
async def disconnect_source(code: str, who: Principal = CurrentPrincipal) -> dict[str, Any]:
    ensure_step_up(who)
    try:
        await sources.disconnect(code, who.user_id)
    except SourceError as exc:
        raise _source_error(exc) from exc
    return await _view_now()


class CatalogIn(BaseModel):
    """A company's own JSON catalogue (ADR-0028 §A). The configuration itself is validated by the adapter."""

    model_config = ConfigDict(extra="forbid")
    name_ka: str = Field(min_length=2, max_length=80)
    name_en: str = Field(min_length=2, max_length=80)
    config: dict[str, Any]

    @field_validator("config")
    @classmethod
    def _small(cls, v: dict[str, Any]) -> dict[str, Any]:
        if len(json.dumps(v)) > 20_000:
            raise ValueError("configuration too large")
        return v


@router.get("/agent/adapters/example")
async def catalog_example() -> dict[str, Any]:
    """The configuration a company starts from when it adds its own catalogue (the industry's own row)."""
    async with db.session_scope() as s:
        tenant = await s.get(Tenant, tenancy.require())
        example = await sources.catalog_example(s, tenant.profile_code or "") if tenant else None
    return {"config": example}


@router.post("/agent/adapters", status_code=201)
async def add_catalog(body: CatalogIn, who: Principal = CurrentPrincipal) -> dict[str, Any]:
    ensure_step_up(who)  # a new place the agent reads from is a sensitive change
    try:
        await sources.add_catalog(get_context(), body.name_ka, body.name_en, body.config, who.user_id)
    except SourceError as exc:
        raise _source_error(exc) from exc
    return await _view_now()


@router.delete("/agent/adapters/{code}")
async def remove_catalog(code: str, who: Principal = CurrentPrincipal) -> dict[str, Any]:
    ensure_step_up(who)
    try:
        await sources.remove_catalog(code, who.user_id)
    except SourceError as exc:
        raise AppError(404, "unknown_adapter", "no such source of yours") from exc
    return await _view_now()
