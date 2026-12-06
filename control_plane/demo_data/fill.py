"""Sample activity for a visitor's demo company (ADR-0032), so that every page and panel shows something.

The data is a file per industry (`<PROFILE>.json`); an industry without a file is left empty. Nothing is
written around the services: each request is created and submitted through the journal, the agent searches
the auction feeds, and purchases go through the Guard to the mock bank. Statuses, limits, the ledger, the
audit chain and the notifications therefore agree with each other, as in real use.

Only a demo company on test payments is filled. A failure leaves the demo usable and is logged.
"""

from __future__ import annotations

import asyncio
import json
import logging
from datetime import timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

from sqlmodel import col, select

from control_plane import clock, db, tenancy
from control_plane.audit import chain
from control_plane.context import AppContext
from control_plane.fx import rates as fx
from control_plane.guard import service as guard
from control_plane.identity.domain import mask_phone, normalise_email, normalise_phone
from control_plane.industries import service as industry
from control_plane.journal import agent, agent_settings
from control_plane.journal import service as journal
from control_plane.journal.models import Candidate
from control_plane.mandates import service as mandates
from control_plane.mandates.schema import Limits, MandateTerms
from control_plane.models import IndustryProfile, Mandate, Membership, NotificationRecipient, Tenant
from control_plane.notify import rules
from control_plane.security import Principal
from control_plane.seed import EnterCard, http_enter_card

log = logging.getLogger("demo.fill")
HERE = Path(__file__).resolve().parent
_running: set[asyncio.Task] = set()


def plan(profile_code: str | None) -> dict[str, Any] | None:
    path = HERE / f"{profile_code}.json"
    if not profile_code or not path.is_file():
        return None
    return json.loads(path.read_text(encoding="utf-8"))


def fill_later(ctx: AppContext, tenant_ids: list[str]) -> None:
    """Start filling after the response is sent; the visitor does not wait for it."""
    task = asyncio.create_task(_fill_all(ctx, tenant_ids))
    _running.add(task)
    task.add_done_callback(_running.discard)


async def _fill_all(ctx: AppContext, tenant_ids: list[str]) -> None:
    for tenant_id in tenant_ids:
        try:
            await fill(ctx, tenant_id)
        except Exception:
            log.exception("demo company %s: sample activity not created", tenant_id)


async def fill(ctx: AppContext, tenant_id: str, enter_card: EnterCard | None = None) -> int:
    """Returns how many requests were written (0 = nothing to do)."""
    with tenancy.use(tenant_id):
        async with db.session_scope() as s:
            tenant = await s.get(Tenant, tenant_id)
            data = plan(tenant.profile_code if tenant else None)
            if (
                tenant is None
                or data is None
                or not tenant.is_demo
                or ctx.settings.payment_provider != "mock"
            ):
                return 0
            base = tenant.base_currency
        rate = await _usd_rate(ctx, base)
        user_id = await _owner(tenant_id)
        await _settings(tenant_id, data, rate, user_id)
        if data.get("mandate"):
            await _mandate(ctx, data["mandate"], enter_card or http_enter_card)
        await _recipients(data.get("recipients", []), user_id)
        ids = [await _submit(tenant_id, r["fields"], data, user_id) for r in data["requests"]]
        await agent.process_outbox()
        for rid, r in zip(ids, data["requests"], strict=True):
            if r.get("buy"):
                await _buy(ctx, rid, r, user_id)
    return len(ids)


async def _usd_rate(ctx: AppContext, base: str) -> Decimal:
    if base == "USD":
        return Decimal(1)
    snap = await fx.snapshot(ctx.settings, "USD")
    if snap is None:
        raise RuntimeError("no USD rate: the sample purchases would not be comparable")
    return snap.rate / snap.quantity


async def _owner(tenant_id: str) -> str | None:
    with tenancy.use(None):
        async with db.session_scope() as s:
            row = (
                await s.exec(
                    select(Membership)
                    .where(Membership.tenant_id == tenant_id)
                    .order_by(col(Membership.created_at))
                )
            ).first()
            return row.user_id if row else None


async def _settings(tenant_id: str, data: dict[str, Any], rate: Decimal, user_id: str | None) -> None:
    limits = {k: int(Decimal(v) * rate * 100) for k, v in data.get("limits_usd", {}).items()}
    async with db.session_scope() as s:
        tenant = await s.get(Tenant, tenant_id)
        profile = await s.get(IndustryProfile, tenant.profile_code if tenant else "")
        if tenant is None or profile is None:
            raise LookupError("demo company or its industry is gone")
        if "industry_24h_limit" in limits:
            await industry.save(
                s, tenant, profile, {"industry_24h_limit": limits["industry_24h_limit"]}, user_id
            )
        agent_changes = dict(data.get("agent", {}))
        if "global_24h_limit" in limits:
            agent_changes["global_24h_limit"] = limits["global_24h_limit"]
        if agent_changes:
            await agent_settings.save(s, tenant, agent_changes, user_id)


async def _mandate(ctx: AppContext, plan_: dict[str, Any], enter_card: EnterCard) -> None:
    """The company's signed rules with a card bound on the mock bank's page, as a person would do it."""
    now = clock.now()
    terms = MandateTerms(
        source_text=plan_["source_text"],
        limits=Limits(**{k: Decimal(v) for k, v in plan_["limits"].items()}),
        valid_from=now,
        valid_until=now + timedelta(days=int(plan_.get("valid_days", 90))),
    )
    async with db.session_scope() as s:
        if await mandates.active(s) is not None:
            return
        m, url = await mandates.create_and_bind(ctx, s, terms)
        pk = m.pk
    if url:
        await enter_card(url)
    async with db.session_scope() as s:
        m = await s.get(Mandate, pk)
        if m is not None:
            await mandates.finalize_binding(ctx, s, m)


async def _recipients(rows: list[dict[str, Any]], user_id: str | None) -> None:
    """Who is told about which event (as if added in Settings → Recipients), before anything happens."""
    who = Principal("session", user_id=user_id)
    async with db.session_scope() as s:
        for r in rows:
            address = (
                normalise_phone(r["address"]) if r["channel"] == "sms" else normalise_email(r["address"])
            )
            s.add(
                NotificationRecipient(
                    tenant_id=tenancy.require(), event=r["event"], channel=r["channel"], address=address,
                    label=r.get("label"), created_by=user_id,
                )
            )  # fmt: skip
            await rules.include_channel(s, r["event"], r["channel"], who)
            shown = mask_phone(address) if r["channel"] == "sms" else address
            await chain.append(
                s,
                "human",
                "notify.recipient_added",
                {"event": r["event"], "channel": r["channel"], "to": shown},
            )


async def _submit(tenant_id: str, fields: dict[str, Any], data: dict[str, Any], user_id: str | None) -> int:
    today = clock.local(clock.now()).date()
    watch = (today + timedelta(days=int(data.get("watch_days", 14)))).isoformat()
    async with db.session_scope() as s:
        tenant = await s.get(Tenant, tenant_id)
        assert tenant is not None
        req = await journal.create_draft(s, tenant, fields | {"watch_until": watch}, [], user_id)
        await journal.submit(s, req, user_id, today)
        assert req.id is not None
        return req.id


async def _buy(ctx: AppContext, request_id: int, r: dict[str, Any], user_id: str | None) -> None:
    async with db.session_scope() as s:
        cand = (
            await s.exec(
                select(Candidate).where(
                    Candidate.request_id == request_id, Candidate.external_ref == r["buy"]
                )
            )
        ).first()
        cand_id = cand.id if cand and cand.status != "EXCLUDED" else None
    if cand_id is None:
        log.warning("demo request %s: %s is not a candidate; not bought", request_id, r["buy"])
        return
    tx_id = await guard.start(ctx, cand_id, key=f"demo-{request_id}-{cand_id}", by="user", user_id=user_id)
    if r.get("then") == "refund":
        await guard.refund(ctx, tx_id, user_id)
    elif r.get("then") == "reject":
        await guard.reject(tx_id, user_id)
        await guard.release_holds(ctx)
