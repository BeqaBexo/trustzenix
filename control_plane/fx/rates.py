"""National Bank of Georgia official exchange rates (public API), kept in PostgreSQL (ADR-0011, ADR-0014).

One sync per Tbilisi day: a lease row in `fx_sync` makes several instances fetch once, without holding
a DB transaction open during the HTTP call. Rates are exact decimals parsed from the formatted string
(never float). Receipts use them as information; purchases convert with them and fail closed
when none is fresh enough.
"""

from __future__ import annotations

import asyncio
import json
import logging
from datetime import date, datetime, timedelta
from decimal import ROUND_HALF_UP, Decimal
from typing import Any

import httpx
from sqlalchemy import text
from sqlmodel import col, select

from control_plane import clock, db
from control_plane.config import Settings
from control_plane.fx.convert import Snapshot
from control_plane.models import FxRate, FxSync

log = logging.getLogger("trustzenix.fx")
LOOKBACK_DAYS = 6  # weekends/holidays: NBG publishes the last working day's rate


LEASE_S = 60


async def rates_for(settings: Settings, day: date) -> list[FxRate]:
    """Stored rates for `day` (or the closest earlier published day); syncs that day once when missing."""
    if settings.fx_provider == "off":
        return []
    cached = await _cached(settings, day)
    if len(cached) == len(settings.fx_currencies):
        return cached
    await sync_day(settings, day)
    return await _cached(settings, day)


async def snapshot(settings: Settings, currency: str, day: date | None = None) -> Snapshot | None:
    """Rate to convert with today: None when no rate is at most FX_MAX_AGE_DAYS old (fail closed)."""
    if currency == "GEL":
        return Snapshot("GEL", Decimal(1), 1, day or clock.local(clock.now()).date())
    day = day or clock.local(clock.now()).date()
    for row in await rates_for(settings, day):
        if row.code == currency and (day - row.rate_date).days <= settings.fx_max_age_days:
            return Snapshot(currency, row.rate, row.quantity, row.rate_date)
    return None


async def _claim(day: date, wanted: int) -> bool:
    """Take the day's lease unless it is done or someone else holds it. Committed before any HTTP call.
    A day done with fewer rates than now configured (a currency was added) is fetched again, at most every
    10 minutes."""
    async with db.session_scope() as s:
        row = (
            await s.execute(
                text(
                    "INSERT INTO fx_sync (sync_date, status, attempts, lease_until) "
                    "VALUES (:d, 'running', 1, now() + make_interval(secs => :lease)) "
                    "ON CONFLICT (sync_date) DO UPDATE SET status = 'running', "
                    "attempts = fx_sync.attempts + 1, lease_until = EXCLUDED.lease_until "
                    "WHERE (fx_sync.status <> 'ok' OR (fx_sync.rates < :wanted "
                    "AND fx_sync.finished_at < now() - interval '10 minutes')) "
                    "AND (fx_sync.lease_until IS NULL OR fx_sync.lease_until < now()) "
                    "RETURNING sync_date"
                ),
                {"d": day, "lease": LEASE_S, "wanted": wanted},
            )
        ).first()
    return row is not None


async def sync_day(settings: Settings, day: date) -> str:
    """ok | skipped (done or another instance is on it) | failed | off. Safe to call any number of times."""
    if settings.fx_provider == "off":
        return "off"
    if not await _claim(day, len(settings.fx_currencies)):
        return "skipped"
    fetched = await _fetch(settings, day)  # outside any DB transaction
    async with db.session_scope() as s:
        for r in fetched:
            if await s.get(FxRate, (r.rate_date, r.code)) is None:
                s.add(r)
        state = await s.get(FxSync, day)
        assert state is not None
        state.status = "ok" if fetched else "failed"  # a missing currency is retried later (see _claim)
        state.rates, state.finished_at, state.lease_until = len(fetched), clock.now(), None
    log.info("NBG rates for %s: %s (%d)", day, state.status, len(fetched))
    return state.status


async def run_daily(settings: Settings) -> None:
    """Background loop: make sure today's rates are stored; check again every FX_SYNC_CHECK_S."""
    while True:
        try:
            await sync_day(settings, clock.local(clock.now()).date())
        except Exception:  # keep the loop alive; the next pass retries
            log.exception("NBG daily sync failed")
        await asyncio.sleep(settings.fx_sync_check_s)


async def _cached(settings: Settings, day: date) -> list[FxRate]:
    async with db.session_scope() as s:
        q = select(FxRate).where(
            col(FxRate.rate_date) <= day,
            col(FxRate.rate_date) >= day - timedelta(days=LOOKBACK_DAYS),
            col(FxRate.code).in_(settings.fx_currencies),
        )
        rows = (await s.exec(q.order_by(col(FxRate.rate_date).desc()))).all()
    latest: dict[str, FxRate] = {}
    for r in rows:
        latest.setdefault(r.code, r)
    return [latest[c] for c in settings.fx_currencies if c in latest]


async def _fetch(settings: Settings, day: date) -> list[FxRate]:
    """One request per currency: NBG sometimes answers a multi-currency query with an empty list (seen
    2026-12-05), while single-currency queries keep working. A currency that fails is missing for now and is
    asked again later (see _claim)."""
    found: list[FxRate] = []
    async with httpx.AsyncClient(timeout=settings.fx_timeout_s) as client:
        for code in settings.fx_currencies:
            found += await _fetch_one(client, settings.nbg_rates_url, code, day)
    return found


async def _fetch_one(client: httpx.AsyncClient, url: str, code: str, day: date) -> list[FxRate]:
    try:
        r = await client.get(url, params={"currencies": code, "date": day.isoformat()})
        r.raise_for_status()
        return [rate for rate in parse(r.text) if rate.code == code]
    except (httpx.HTTPError, ValueError, KeyError) as exc:
        log.warning("NBG %s rate unavailable for %s: %s", code, day, exc)
        return []


def parse(body: str) -> list[FxRate]:
    data: list[dict[str, Any]] = json.loads(body, parse_float=Decimal)
    out: list[FxRate] = []
    for block in data:
        for c in block["currencies"]:
            valid = datetime.fromisoformat(c["validFromDate"].replace("Z", "+00:00")).date()
            out.append(
                FxRate(
                    rate_date=valid,
                    code=c["code"],
                    quantity=int(c["quantity"]),
                    rate=Decimal(c["rateFormated"]),
                )
            )
    return out


def equivalent(amount_gel: Decimal, rate: FxRate) -> Decimal:
    """GEL → currency at the official rate (GEL per `quantity` units), 2 places."""
    return (amount_gel * rate.quantity / rate.rate).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
