"""Source adapters' use cases (ADR-0025): connect, test, disconnect, bring offers in for open requests, and
re-fetch one offer before the Guard pays. Network calls never run inside a database transaction: each use case
reads in one short transaction, talks to the source, then writes in another."""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass, field
from decimal import ROUND_HALF_UP, Decimal
from typing import Any

import httpx
from sqlmodel import col, select
from sqlmodel.ext.asyncio.session import AsyncSession

from control_plane import clock, db, halt, tenancy
from control_plane.audit import chain
from control_plane.context import AppContext
from control_plane.fx import rates as fx
from control_plane.journal.domain.status import RequestStatus
from control_plane.journal.models import (
    AgentAdapter,
    CompanyAdapter,
    FieldDefinition,
    JournalOutbox,
    Request,
    SourceOffer,
)
from control_plane.models import PlatformSetting, Tenant
from control_plane.sources import queries, registry, vault
from control_plane.sources.domain import Offer, SourceError
from control_plane.sources.ports import Provider

log = logging.getLogger("sources")
MONEY_TYPES = ("money", "range_money")
transport: httpx.AsyncBaseTransport | None = None  # tests replace the network here


@dataclass
class Link:
    """Everything needed to call one connected source, read in a transaction and used outside it."""

    code: str
    provider: str
    environment: str
    values: dict[str, str]
    compare_currency: str
    config: dict[str, Any] = field(default_factory=dict)
    jobs: list[queries.Query] = field(default_factory=list)


# ── reading ────────────────────────────────────────────────────────────────────────────────────────
async def _int_setting(s: AsyncSession, key: str, default: int) -> int:
    row = await s.get(PlatformSetting, key)
    try:
        return int(row.value) if row and row.value.strip() else default
    except ValueError:
        return default


async def _own(s: AsyncSession, code: str) -> CompanyAdapter | None:
    return (await s.exec(select(CompanyAdapter).where(CompanyAdapter.adapter_code == code))).first()


async def _adapter(s: AsyncSession, code: str) -> tuple[Tenant, AgentAdapter, Provider]:
    tenant = await s.get(Tenant, tenancy.require())
    adapter = await s.get(AgentAdapter, code)
    spec = registry.provider(adapter.provider if adapter else None)
    if tenant is None or adapter is None or adapter.profile_code != tenant.profile_code or spec is None:
        raise SourceError("invalid_settings", "unknown source")
    return tenant, adapter, spec


def _connection(row: CompanyAdapter | None, spec: Provider, masked: dict[str, str]) -> dict[str, Any]:
    environment = (row.environment if row else None) or spec.environments[0]
    return {
        "environment": environment,
        "environments": list(spec.environments),
        "test_environments": sorted(spec.test_environments),
        "status": row.status if row else None,
        "last_ok_at": row.last_ok_at if row else None,
        "last_error": row.last_error if row else None,
        "docs_url": spec.docs_url,
        "fields": [
            {
                "key": f.key,
                "type": f.type,
                "required": f.required,
                "environments": list(f.environments),
                "options": list(f.options),
                "value": (row.settings_json.get(f.key) if row else None) if f.type != "secret" else None,
                "last4": masked.get(f.key),
            }
            for f in spec.fields
        ],
    }


async def view(s: AsyncSession, profile_code: str) -> list[dict[str, Any]]:
    """The company's sources for its industry: demo feeds and live APIs with their connection state."""
    rows = (
        await s.exec(
            select(AgentAdapter).where(AgentAdapter.profile_code == profile_code, AgentAdapter.active)
        )
    ).all()
    own = {c.adapter_code: c for c in (await s.exec(select(CompanyAdapter))).all()}
    shown = []
    for a in sorted(rows, key=lambda r: (r.provider is None, r.code)):
        row, spec = own.get(a.code), registry.provider(a.provider)
        item: dict[str, Any] = {
            "code": a.code,
            "name": {"ka": a.name_ka, "en": a.name_en},
            "kind": a.kind,
            "base_url": a.base_url,
            "auth": a.auth,
            "live": spec is not None,
            "enabled": switched_on(a, row),
            "own": a.tenant_id is not None,
            "auto": auto_connected(a),
        }
        if spec is not None:
            item["connection"] = _connection(row, spec, await vault.masked(s, a.code))
        shown.append(item)
    return shown


def auto_connected(adapter: AgentAdapter) -> bool:
    """A keyless source marked `auto_connect` in its row (data) works without a connect step."""
    return adapter.provider is not None and bool(adapter.config_json.get("auto_connect"))


def switched_on(adapter: AgentAdapter, row: CompanyAdapter | None) -> bool:
    if adapter.provider is None or auto_connected(adapter):
        return row.enabled if row else True  # a demo feed is on until the company turns it off
    return bool(row and row.enabled and row.status == "connected")  # a live API: only once connected


# ── connecting ─────────────────────────────────────────────────────────────────────────────────────
def _split(spec: Provider, environment: str, given: dict[str, str]) -> tuple[dict[str, str], dict[str, str]]:
    """The person's input → (non-secret settings, secrets); unknown keys and bad values are refused."""
    allowed = {f.key: f for f in spec.fields_for(environment)}
    settings, secrets = {}, {}
    for key, raw in given.items():
        f = allowed.get(key)
        value = raw.strip()
        if f is None:
            raise SourceError("invalid_settings", key)
        if not value:
            continue
        if f.options and value not in f.options:
            raise SourceError("invalid_settings", key)
        if f.pattern and not re.fullmatch(f.pattern, value.lower()):
            raise SourceError("invalid_settings", key)
        (secrets if f.type == "secret" else settings)[key] = value.lower() if f.pattern else value
    return settings, secrets


async def connect(
    ctx: AppContext, code: str, environment: str, given: dict[str, str], user_id: str | None
) -> None:
    """Check the connection with the new values first; save (encrypted) only when the source answered."""
    async with db.session_scope() as s:
        tenant, adapter, spec = await _adapter(s, code)
        if environment not in spec.environments:
            raise SourceError("invalid_settings", "environment")
        settings, secrets = _split(spec, environment, given)
        values = await vault.load(ctx, s, code) | settings | secrets
        config = dict(adapter.config_json)
    await registry.build(spec.code, environment, values, transport, config).check()
    async with db.session_scope() as s:
        await vault.save(ctx, s, tenant.id, code, secrets, user_id)
        row = await _own(s, code) or CompanyAdapter(tenant_id=tenant.id, adapter_code=code, enabled=True)
        row.enabled, row.environment, row.settings_json = True, environment, settings
        row.status, row.last_ok_at, row.last_error, row.connected_by = "connected", clock.now(), None, user_id
        row.updated_at = clock.now()
        s.add(row)
        await chain.append(
            s,
            "human",
            "source.connected",
            {
                "adapter": code,
                "environment": environment,
                "fields": sorted(settings | secrets),
                "by": user_id,
            },
        )


async def test(ctx: AppContext, code: str, user_id: str | None) -> None:
    """The "Test connection" button: asks the source with the saved values and records the outcome."""
    async with db.session_scope() as s:
        _, adapter, spec = await _adapter(s, code)
        row = await _own(s, code)
        default = spec.environments[0] if auto_connected(adapter) else None
        environment = (row.environment if row else None) or default
        if environment is None:
            raise SourceError("needs_credentials")
        values = await vault.load(ctx, s, code) | (row.settings_json if row else {})
        config = dict(adapter.config_json)
    error: SourceError | None = None
    try:
        await registry.build(spec.code, environment, values, transport, config).check()
    except SourceError as exc:
        error = exc
    async with db.session_scope() as s:
        await _record(s, code, error)
        await chain.append(s, "human", "source.tested", {"adapter": code, "ok": error is None, "by": user_id})
    if error is not None:
        raise error


async def disconnect(code: str, user_id: str | None) -> None:
    async with db.session_scope() as s:
        await _adapter(s, code)
        await vault.clear(s, code)
        row = await _own(s, code)
        if row is not None:
            row.enabled, row.status, row.environment, row.settings_json = False, None, None, {}
            row.last_error, row.updated_at = None, clock.now()
        own_offers = select(SourceOffer).where(
            SourceOffer.source == code, col(SourceOffer.tenant_id).is_not(None)
        )
        for offer in (await s.exec(own_offers)).all():
            offer.active = False
        await chain.append(s, "human", "source.disconnected", {"adapter": code, "by": user_id})


async def _record(s: AsyncSession, code: str, error: SourceError | None) -> None:
    row = await _own(s, code)
    if row is None:
        return
    row.status = "connected" if error is None else "error"
    row.last_error = error.code if error else None
    if error is None:
        row.last_ok_at = clock.now()


# ── bringing offers in ─────────────────────────────────────────────────────────────────────────────
async def _links(ctx: AppContext, s: AsyncSession, profile_code: str) -> list[Link]:
    adapters = (
        await s.exec(
            select(AgentAdapter).where(
                AgentAdapter.profile_code == profile_code,
                AgentAdapter.active,
                col(AgentAdapter.provider).is_not(None),
            )
        )
    ).all()
    links = []
    for a in adapters:
        row = await _own(s, a.code)
        spec = registry.provider(a.provider)
        default = spec.environments[0] if spec and auto_connected(a) else None
        environment = (row.environment if row else None) or default
        if not switched_on(a, row) or spec is None or not environment:
            continue
        values = await vault.load(ctx, s, a.code) | (row.settings_json if row else {})
        compare = str(a.config_json.get("compare_currency") or "GEL")
        links.append(Link(a.code, spec.code, environment, values, compare, a.config_json))
    return links


async def _due(s: AsyncSession, link: Link, watch_s: int) -> list[Request]:
    """Requests about to be searched (submitted, still in the outbox) always; open ones (watched, or with
    candidates not yet bought) on an interval, so a new or changed offer is noticed (ADR-0028 §C)."""
    waiting = select(JournalOutbox).where(
        JournalOutbox.topic == "request_submitted", col(JournalOutbox.processed_at).is_(None)
    )
    ids = [o.payload_json.get("request_id") for o in (await s.exec(waiting)).all()]
    found = list((await s.exec(select(Request).where(col(Request.id).in_(ids)))).all()) if ids else []
    row = await _own(s, link.code)
    last = row.last_fetch_at if row else None
    if last is None or (clock.now() - last).total_seconds() >= watch_s:
        open_ = (RequestStatus.WATCHING, RequestStatus.CANDIDATES_READY)  # still waiting or still deciding
        found += (await s.exec(select(Request).where(col(Request.status).in_(open_)))).all()
    return found


async def collect(ctx: AppContext) -> int:
    """For the current company: ask its connected live sources about its open requests; store the offers."""
    async with db.session_scope() as s:
        tenant = await s.get(Tenant, tenancy.require())
        if tenant is None or not tenant.profile_code or await halt.stopped(s):
            return 0
        links = await _links(ctx, s, tenant.profile_code)
        watch_s = await _int_setting(s, "sources.watch_interval_s", 900)
        for link in links:
            for req in await _due(s, link, watch_s):
                link.jobs += queries.build(tenant.profile_code, req.criteria_json)
        money_keys = {
            d.key for d in (await s.exec(select(FieldDefinition))).all() if d.value_type in MONEY_TYPES
        }
    stored = 0
    for link in [x for x in links if x.jobs]:
        offers, error = await _ask(link)
        offers = [await _comparable(ctx, o, link.compare_currency, money_keys) for o in offers]
        async with db.session_scope() as s:
            stored += await _store(s, tenant.id, tenant.profile_code, link.code, offers)
            row = await _own(s, link.code)
            if row is None:  # an auto-connected source gets its row on first use (status, last fetch)
                row = CompanyAdapter(
                    tenant_id=tenant.id, adapter_code=link.code, enabled=True, environment=link.environment
                )
                s.add(row)
            await _record(s, link.code, error)
            row.last_fetch_at = clock.now()
    return stored


async def _ask(link: Link) -> tuple[list[Offer], SourceError | None]:
    try:
        port = registry.build(link.provider, link.environment, link.values, transport, link.config)
        unique = list(dict.fromkeys(link.jobs))
        found: dict[str, Offer] = {}
        for query in unique[:10]:  # rate limits: at most ten searches per source per round
            for offer in await port.search(query):
                found.setdefault(offer.external_ref, offer)
        return list(found.values()), None
    except SourceError as exc:
        log.info("source %s: %s", link.code, exc.code)
        return [], exc


async def _comparable(ctx: AppContext, offer: Offer, target: str, money_keys: set[str]) -> Offer:
    """Money attributes the journal compares → the industry's comparison currency (NBG rates); a value that
    cannot be converted is left out (the check then fails closed instead of comparing apples with pears)."""
    if offer.currency == target:
        return offer
    attrs = dict(offer.attrs)
    for key in money_keys & attrs.keys():
        converted = await _convert(ctx, Decimal(str(attrs[key])), offer.currency, target)
        if converted is None:
            attrs.pop(key)
        else:
            attrs[key] = str(converted)
    return Offer(offer.external_ref, offer.title, offer.price_minor, offer.currency, attrs, offer.url)


async def _convert(ctx: AppContext, amount: Decimal, source: str, target: str) -> Decimal | None:
    src, dst = await fx.snapshot(ctx.settings, source), await fx.snapshot(ctx.settings, target)
    if src is None or dst is None:
        return None
    gel = amount * src.rate / src.quantity
    return (gel * dst.quantity / dst.rate).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


CHANGES = "journal.offers_changed"


def _changed(row: SourceOffer, offer: Offer) -> bool:
    """New, back on sale, another price or another stock: the agent should look again (ADR-0028 §C)."""
    old_stock = (row.attrs_json.get("_facts") or {}).get("stock")
    new_stock = (offer.attrs.get("_facts") or {}).get("stock")
    return not row.active or row.price_minor != offer.price_minor or old_stock != new_stock


async def _store(s: AsyncSession, tenant_id: str, profile: str, code: str, offers: list[Offer]) -> int:
    changed: list[str] = []
    for offer in offers:
        row = (
            await s.exec(
                select(SourceOffer).where(
                    SourceOffer.tenant_id == tenant_id,
                    SourceOffer.source == code,
                    SourceOffer.external_ref == offer.external_ref,
                )
            )
        ).first()
        if row is None:
            row = SourceOffer(
                tenant_id=tenant_id, profile_code=profile, source=code, external_ref=offer.external_ref,
                title="", price_minor=0, currency=offer.currency,
            )  # fmt: skip
            s.add(row)
            changed.append(offer.external_ref)
        elif _changed(row, offer):
            changed.append(offer.external_ref)
        _fill(row, offer)
    if changed:  # the journal agent re-checks open requests after this transaction
        payload = {"source": code, "refs": changed}
        s.add(JournalOutbox(tenant_id=tenant_id, topic=CHANGES, payload_json=payload))
    return len(offers)


def _fill(row: SourceOffer, offer: Offer) -> None:
    row.title, row.price_minor, row.currency = offer.title, offer.price_minor, offer.currency
    row.attrs_json, row.url, row.active, row.fetched_at = offer.attrs, offer.url, True, clock.now()


# ── before paying ──────────────────────────────────────────────────────────────────────────────────
async def refresh(ctx: AppContext, source: str, external_ref: str) -> None:
    """Ask a live source for one offer again, right before the Guard decides. A demo feed is left alone.
    Gone → the offer is closed; the source failing → the offer stays stale and the Guard won't pay on it."""
    async with db.session_scope() as s:
        adapter = await s.get(AgentAdapter, source)
        tenant = await s.get(Tenant, tenancy.require())
        if adapter is None or adapter.provider is None or tenant is None:
            return
        links = {x.code: x for x in await _links(ctx, s, adapter.profile_code)}
        money_keys = {
            d.key for d in (await s.exec(select(FieldDefinition))).all() if d.value_type in MONEY_TYPES
        }
    link = links.get(source)
    if link is None:
        return
    try:
        port = registry.build(link.provider, link.environment, link.values, transport, link.config)
        offer = await port.fetch(external_ref)
    except SourceError as exc:
        log.info("refresh %s/%s failed: %s", source, external_ref, exc.code)
        return
    if offer is not None:
        offer = await _comparable(ctx, offer, link.compare_currency, money_keys)
    async with db.session_scope() as s:
        row = (
            await s.exec(
                select(SourceOffer).where(
                    SourceOffer.tenant_id == tenant.id,
                    SourceOffer.source == source,
                    SourceOffer.external_ref == external_ref,
                )
            )
        ).first()
        if row is None:
            return
        if offer is None:
            row.active, row.fetched_at = False, clock.now()
        else:
            _fill(row, offer)


async def fresh_enough(s: AsyncSession, offer: SourceOffer) -> bool:
    """A company's own (live) offer counts only when it was fetched recently; demo feeds always count."""
    if offer.tenant_id is None:
        return True
    max_age = await _int_setting(s, "sources.offer_max_age_s", 300)
    return offer.fetched_at is not None and (clock.now() - offer.fetched_at).total_seconds() <= max_age


# ── a company's own catalogues (ADR-0028 §A: a new source is configuration, not code) ──────────────
async def add_catalog(
    ctx: AppContext, name_ka: str, name_en: str, config: dict[str, Any], user_id: str | None
) -> str:
    """Validate the configuration, refuse private hosts, try it once, then save it as the company's own
    source (switched on). Returns its code."""
    from control_plane.sources.adapters import catalog

    parsed = catalog.parse(config)
    await catalog.guard_public_host(parsed.host)
    clean_config = parsed.model_dump() | {"auto_connect": True}
    await registry.build(catalog.PROVIDER.code, "live", {}, transport, clean_config).check()
    async with db.session_scope() as s:
        tenant = await s.get(Tenant, tenancy.require())
        if tenant is None or not tenant.profile_code:
            raise SourceError("invalid_settings", "company")
        code = f"own_{tenant.id[-6:]}_{clock.now().strftime('%y%m%d%H%M%S')}".lower()
        s.add(
            AgentAdapter(
                code=code, profile_code=tenant.profile_code, name_ka=name_ka, name_en=name_en, kind="api",
                base_url=f"https://{parsed.host}", auth="none", provider=catalog.PROVIDER.code,
                config_json=clean_config, tenant_id=tenant.id, created_by=user_id,
            )
        )  # fmt: skip
        await chain.append(s, "human", "source.added", {"adapter": code, "host": parsed.host, "by": user_id})
    return code


async def catalog_example(s: AsyncSession, profile_code: str) -> dict[str, Any] | None:
    """A starting point for a company's own catalogue: the platform's own catalogue row for this industry
    (data), without the keys only the platform sets."""
    from control_plane.sources.adapters import catalog

    row = (
        await s.exec(
            select(AgentAdapter).where(
                AgentAdapter.profile_code == profile_code,
                AgentAdapter.provider == catalog.PROVIDER.code,
                col(AgentAdapter.tenant_id).is_(None),
                AgentAdapter.active,
            )
        )
    ).first()
    if row is None:
        return None
    return {k: v for k, v in row.config_json.items() if k not in catalog.ROW_KEYS}


async def remove_catalog(code: str, user_id: str | None) -> None:
    """Only a company's own source can be removed; its offers close and it stops being searched."""
    async with db.session_scope() as s:
        adapter = await s.get(AgentAdapter, code)
        if adapter is None or adapter.tenant_id is None or adapter.tenant_id != tenancy.require():
            raise SourceError("invalid_settings", "not your source")
        adapter.active = False
        for offer in (await s.exec(select(SourceOffer).where(SourceOffer.source == code))).all():
            offer.active = False
        await chain.append(s, "human", "source.removed", {"adapter": code, "by": user_id})
