"""US-14 USD prices (ADR-0014): NBG rate once a day in PostgreSQL, exact conversion, signed per cart."""

from __future__ import annotations

import json
from dataclasses import replace
from datetime import date, datetime, timedelta
from decimal import Decimal

import httpx
import pytest
from sqlmodel import select

from control_plane import clock, db
from control_plane.agent.tools import ToolGateway
from control_plane.canonical import content_hash
from control_plane.config import Settings
from control_plane.fx import rates
from control_plane.fx.convert import quote_in_gel, to_gel_minor
from control_plane.mandates import service as mandates
from control_plane.mandates.schema import FxQuote
from control_plane.mandates.signer import sign_payload
from control_plane.merchant_import import service as hosted
from control_plane.models import AuditLog, FxRate, FxSync, Offer
from control_plane.policy.checks import chain_integrity
from control_plane.policy.types import PolicyInput
from control_plane.seed import seed
from tests import factories as f
from tests.harness import System, build_system
from tests.test_merchant_import import PAYEE


def replace_settings(**changes: object) -> Settings:
    return Settings(_env_file=None).model_copy(update=changes)  # type: ignore[call-arg]


TODAY = date(2026, 12, 4)
USD = Decimal("2.7012")


def test_conversion_is_exact_and_half_up() -> None:
    assert to_gel_minor(1000, USD, 1) == 2701  # 10.00 USD → 27.012 → 27.01 GEL
    assert to_gel_minor(1, Decimal("2.5"), 1) == 3  # 0.025 → 0.03 (half-up)
    assert to_gel_minor(1732, Decimal("1.7321"), 100) == 30  # per-100 quotation


def test_quote_lines_convert_one_by_one_and_a_hidden_delta_stays_visible() -> None:
    quote = {"lines": [{"sku": "A", "qty": 3, "unit_price": "9.99"}], "total": "29.97"}
    units, total = quote_in_gel(quote, USD, 1)
    assert units == {"A": 2698}
    assert total == 3 * 2698
    swapped = quote | {"total": "39.97"}  # +10 USD not explained by the lines
    assert quote_in_gel(swapped, USD, 1)[1] == 3 * 2698 + 2701


def _usd_cart_input(*, registry_currency: str = "USD", tamper_total: int = 0) -> PolicyInput:
    """A policy input whose signed quote is in USD and whose cart carries the FX terms."""
    base = f.policy_input()
    quote = dict(base.cart.quote_payload) | {"currency": "USD"}
    _units, total_minor = quote_in_gel(quote, USD, 1)
    terms = FxQuote(
        currency="USD", total_original=Decimal(quote["total"]), rate=USD, quantity=1, rate_date=TODAY
    )
    body = base.cart.body.model_copy(
        update={
            "fx": terms,
            "total": Decimal(total_minor + tamper_total) / 100,
            "merchant_signature": sign_payload(f.MERCHANT_KEY, quote),
        }
    )
    cart = replace(
        base.cart,
        body=body,
        cart_hash=content_hash(body.signed_payload()),
        quote_payload=quote,
        search_total_minor=total_minor,
    )
    assert base.registry is not None
    return replace(base, cart=cart, registry=replace(base.registry, currency=registry_currency))


def test_policy_recomputes_the_conversion_and_denies_any_mismatch() -> None:
    assert chain_integrity(_usd_cart_input()).status == "pass"
    assert chain_integrity(_usd_cart_input(tamper_total=1)).code == "quote_cart_mismatch"  # 1 tetri off
    assert chain_integrity(_usd_cart_input(registry_currency="GEL")).code == "quote_cart_mismatch"


# ── daily sync in PostgreSQL ────────────────────────────────────────────────────────────────────────────
def _nbg(day: date, usd: str = "2.7012") -> list[FxRate]:
    return [FxRate(rate_date=day, code="USD", quantity=1, rate=Decimal(usd))]


@pytest.fixture
async def system(pg: None, migrated: str, tmp_path) -> System:
    sys_ = build_system(tmp_path, migrated)
    assert (await seed(sys_.ctx, sys_.enter_card))["status"] == "active"
    return sys_


@pytest.mark.db
async def test_rates_are_fetched_once_a_day_and_stored(
    system: System, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls: list[date] = []

    async def fetch(_settings: object, day: date) -> list[FxRate]:
        calls.append(day)
        return _nbg(day)

    monkeypatch.setattr(rates, "_fetch", fetch)
    settings = system.ctx.settings
    assert await rates.sync_day(settings, TODAY) == "ok"
    assert await rates.sync_day(settings, TODAY) == "skipped"
    snap = await rates.snapshot(settings, "USD", TODAY)
    assert snap
    assert (snap.rate, snap.rate_date) == (USD, TODAY)
    assert calls == [TODAY]  # one HTTP call for the day, however often it is asked
    async with db.session_scope() as s:
        state = await s.get(FxSync, TODAY)
        assert state
        assert (state.status, state.rates, state.attempts) == ("ok", 1, 1)


async def test_nbg_is_asked_once_per_currency_and_a_missing_one_does_not_hide_the_rest(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """NBG sometimes answers a multi-currency query with [] (seen 2026-12-05): one query per currency."""
    seen: list[str] = []

    def answer(request: httpx.Request) -> httpx.Response:
        code = request.url.params["currencies"]
        seen.append(code)
        if code == "GBP":
            return httpx.Response(200, json=[])  # NBG's empty answer for one of them
        rate = {
            "code": code,
            "quantity": 1,
            "rateFormated": "1.8131",
            "validFromDate": "2026-12-05T00:00:00.000Z",
        }
        return httpx.Response(200, json=[{"currencies": [rate]}])

    real = httpx.AsyncClient
    monkeypatch.setattr(httpx, "AsyncClient", lambda **kw: real(transport=httpx.MockTransport(answer), **kw))
    got = await rates._fetch(replace_settings(fx_currencies=["USD", "GBP", "CAD"]), TODAY)
    assert seen == ["USD", "GBP", "CAD"]
    assert [(r.code, r.rate) for r in got] == [("USD", Decimal("1.8131")), ("CAD", Decimal("1.8131"))]


@pytest.mark.db
async def test_a_currency_added_later_is_fetched_without_hammering_nbg(
    system: System, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls: list[date] = []

    async def fetch(_settings: object, day: date) -> list[FxRate]:
        calls.append(day)
        return _nbg(day)  # USD only, while USD, EUR, GBP and CAD are configured

    monkeypatch.setattr(rates, "_fetch", fetch)
    settings = system.ctx.settings
    assert await rates.sync_day(settings, TODAY) == "ok"
    assert await rates.sync_day(settings, TODAY) == "skipped"  # not again within 10 minutes
    async with db.session_scope() as s:
        state = await s.get(FxSync, TODAY)
        assert state
        state.finished_at = clock.now() - timedelta(minutes=11)
    assert await rates.sync_day(settings, TODAY) == "ok"  # a day short of currencies is asked again
    assert calls == [TODAY, TODAY]


@pytest.mark.db
async def test_failed_sync_is_retried_and_stale_rates_fail_closed(
    system: System, monkeypatch: pytest.MonkeyPatch
) -> None:
    outcomes = [[], _nbg(TODAY - timedelta(days=5))]

    async def fetch(_settings: object, _day: date) -> list[FxRate]:
        return outcomes.pop(0)

    monkeypatch.setattr(rates, "_fetch", fetch)
    settings = system.ctx.settings
    assert await rates.sync_day(settings, TODAY) == "failed"
    assert (
        await rates.snapshot(settings, "USD", TODAY) is None
    )  # retried once (on demand), rate is 5 days old
    async with db.session_scope() as s:
        state = await s.get(FxSync, TODAY)
        assert state
        assert (state.status, state.attempts) == ("ok", 2)


@pytest.mark.db
async def test_a_running_lease_keeps_a_second_instance_from_fetching(system: System) -> None:
    async with db.session_scope() as s:
        s.add(
            FxSync(
                sync_date=TODAY, status="running", attempts=1, lease_until=clock.now() + timedelta(seconds=60)
            )
        )
    assert await rates.sync_day(system.ctx.settings, TODAY) == "skipped"


# ── USD merchant end to end through the tool gateway ────────────────────────────────────────────────────
USD_CSV = (
    "sku,title_ka,title_en,category,unit,price_usd,stock,delivery_days,quality,description\n"
    "BEAN-COL-1KG,კოლუმბია 1კგ,Colombia beans 1kg,coffee_beans,kg,45.50,20,3,93,Washed arabica\n"
)


@pytest.mark.db
async def test_usd_merchant_offers_reach_the_agent_in_gel_with_a_frozen_rate(
    system: System, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def fetch(_settings: object, day: date) -> list[FxRate]:
        return _nbg(day)

    monkeypatch.setattr(rates, "_fetch", fetch)
    clock.freeze(datetime(2026, 12, 4, 10, 0, tzinfo=clock.TBILISI))
    async with db.session_scope() as s:
        result = await hosted.import_catalog(system.ctx, s, USD_CSV, "ბინი", "Bean Import", PAYEE)
        mandate = await mandates.require_active(s)
        body = mandates.body_of(mandate)
    assert result["currency"] == "USD"
    mid = result["merchant_id"]
    terms = body.terms.model_copy(update={"allowed_merchants": [*body.terms.allowed_merchants, mid]})
    gateway = ToolGateway(
        system.ctx, "run_fx_test", body.model_copy(update={"terms": terms}), {}, {mid: "USD"}
    )

    out = await gateway._search({"merchant": mid, "query": "colombia"})
    offer = json.loads(out.content)["offers"][0]
    assert (offer["price"], offer["price_original"]) == ("122.90", "45.50 USD")  # 45.50 × 2.7012 = 122.9046
    async with db.session_scope() as s:
        row = (await s.exec(select(Offer).where(Offer.run_id == "run_fx_test"))).one()
        assert (row.price_minor, row.price_orig_minor, row.fx_rate, row.fx_date) == (12290, 4550, USD, TODAY)

    # the next day's rate must not move this run's price: the snapshot is frozen on the run's offers
    async with db.session_scope() as s:
        s.add(FxRate(rate_date=TODAY + timedelta(days=1), code="USD", quantity=1, rate=Decimal("3.0000")))
    clock.freeze(datetime(2026, 12, 5, 10, 0, tzinfo=clock.TBILISI))
    again = ToolGateway(system.ctx, "run_fx_test", body.model_copy(update={"terms": terms}), {}, {mid: "USD"})
    assert (
        json.loads((await again._search({"merchant": mid, "query": "colombia"})).content)["offers"][0][
            "price"
        ]
        == "122.90"
    )


@pytest.mark.db
async def test_without_a_rate_usd_offers_are_withheld(
    system: System, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def fetch(_settings: object, _day: date) -> list[FxRate]:
        return []

    monkeypatch.setattr(rates, "_fetch", fetch)
    async with db.session_scope() as s:
        result = await hosted.import_catalog(system.ctx, s, USD_CSV, "ბინი", "Bean Import", PAYEE)
        body = mandates.body_of(await mandates.require_active(s))
    mid = result["merchant_id"]
    terms = body.terms.model_copy(update={"allowed_merchants": [*body.terms.allowed_merchants, mid]})
    gateway = ToolGateway(
        system.ctx, "run_fx_none", body.model_copy(update={"terms": terms}), {}, {mid: "USD"}
    )
    out = await gateway._search({"merchant": mid, "query": "colombia"})
    assert out.is_error
    assert json.loads(out.content)["error"] == "fx_unavailable"
    async with db.session_scope() as s:
        assert (await s.exec(select(AuditLog).where(AuditLog.event == "fx.unavailable"))).first()


@pytest.mark.db
async def test_a_merchant_answering_in_another_currency_is_dropped(system: System) -> None:
    body = mandates.body_of(await _active())
    gateway = ToolGateway(system.ctx, "run_cur", body, {}, {"merchant_kava": "GEL"})
    system.states["merchant_kava"].currency = "USD"  # the server lies about its currency
    out = json.loads((await gateway._search({"merchant": "merchant_kava", "query": "cup"})).content)
    assert out["offers"] == []
    async with db.session_scope() as s:
        assert (await s.exec(select(AuditLog).where(AuditLog.event == "merchant.currency_mismatch"))).first()


async def _active():
    async with db.session_scope() as s:
        return await mandates.require_active(s)


def test_cart_uses_the_runs_frozen_rate_and_refuses_without_one() -> None:
    from control_plane.purchase import _fx_terms

    frozen = Offer(
        run_id="r", merchant_id="m_usd", sku="A", title="A", category="c", unit="u", price_minor=2698,
        stock=5, delivery_days=1, quality=90, description="", risk_flags=[], currency="USD",
        price_orig_minor=999, fx_rate=USD, fx_quantity=1, fx_date=TODAY,
    )  # fmt: skip
    quote = {"lines": [{"sku": "A", "qty": 2, "unit_price": "9.99"}], "total": "19.98", "currency": "USD"}
    terms = _fx_terms(quote, "USD", {("m_usd", "A"): frozen}, "m_usd")
    assert terms
    fx, (units, total) = terms
    assert (fx.rate, fx.total_original, units, total) == (
        USD,
        Decimal("19.98"),
        {"A": 2698},
        Decimal("53.96"),
    )
    assert _fx_terms(quote, "USD", {}, "m_usd") is False  # no frozen rate → the run is blocked, never guessed
    assert (
        _fx_terms(quote | {"currency": "GEL"}, "USD", {}, "m_usd") is None
    )  # wrong currency → policy denies
    assert _fx_terms(quote, "GEL", {}, "m_usd") is None
