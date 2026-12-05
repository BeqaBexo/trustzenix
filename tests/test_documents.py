"""Receipt documents (ADR-0011): numbered once, frozen, hashed into the audit chain; NBG equivalents."""

from __future__ import annotations

import re
from decimal import Decimal

import pytest
from sqlmodel import select

from control_plane import clock, db
from control_plane.agent.runner import execute_run, start_run
from control_plane.approvals import service as approvals
from control_plane.fx import rates as fx
from control_plane.models import Approval, Cart, FxRate, Payment, ReceiptDocument
from control_plane.payments import service as payments
from control_plane.purchase import pay_after_approval
from control_plane.receipts.service import canonical_hash, sync
from control_plane.seed import seed
from tests.harness import System, build_system
from tests.test_api import _client

NBG_BODY = (
    '[{"date":"2026-12-04T00:00:00.000Z","currencies":['
    '{"code":"USD","quantity":1,"rateFormated":"2.5903","rate":2.5903,"validFromDate":"2026-12-04T00:00:00.000Z"},'
    '{"code":"JPY","quantity":100,"rateFormated":"1.7321","rate":1.7321,"validFromDate":"2026-12-04T00:00:00.000Z"}]}]'
)


def test_nbg_rates_parse_as_exact_decimals_and_convert() -> None:
    usd, jpy = fx.parse(NBG_BODY)
    assert (usd.code, usd.rate, usd.rate_date.isoformat()) == ("USD", Decimal("2.5903"), "2026-12-04")
    assert fx.equivalent(Decimal("311.20"), usd) == Decimal("120.14")
    assert fx.equivalent(Decimal("17.32"), jpy) == Decimal("999.94")  # per-100 quotation


@pytest.mark.db
class TestDocuments:
    @pytest.fixture
    async def system(self, pg: None, migrated: str, tmp_path) -> System:
        sys_ = build_system(tmp_path, migrated, fx_provider="off")
        await seed(sys_.ctx, sys_.enter_card)
        return sys_

    async def _completed_purchase(self, system: System) -> str:
        run_id = await start_run(system.ctx, "შეუკვეთე 500 ჭიქა და 2 კგ ყავა, ორშაბათამდე", lang="ka")
        await execute_run(system.ctx, run_id)
        async with db.session_scope() as s:
            cart = (await s.exec(select(Cart).where(Cart.run_id == run_id))).one()
            approval = (await s.exec(select(Approval).where(Approval.run_id == run_id))).one()
            await approvals.approve(system.ctx, s, approval.id)
        await pay_after_approval(system.ctx, cart.id)
        async with db.session_scope() as s:
            p = (await s.exec(select(Payment).where(Payment.run_id == run_id))).one()
        delivered = await system.ctx.merchants.call(
            "merchant_kava", "simulate_delivery", {"order_id": p.order_id, "mode": "partial"}
        )
        await payments.confirm_delivery(system.ctx, p.id, delivered["delivered_lines"], "photo-1")
        return run_id

    async def test_payment_receipt_is_numbered_frozen_and_anchored(self, system: System) -> None:
        run_id = await self._completed_purchase(system)
        async with _client(system) as api:
            items = (await api.get("/documents", params={"kind": "payment"})).json()["items"]
            assert len(items) == 1
            number = items[0]["number"]
            assert re.fullmatch(r"TZ-\d{4}-\d{6}", number)  # one sequence per year across all kinds
            body = (await api.get(f"/documents/{number}")).json()
        doc = body["document"]
        assert body["integrity"]["valid"]
        assert body["integrity"]["audit_seq"]
        assert doc["amounts"] == {
            "currency": "GEL",
            "held": "340.00",
            "charged": "311.20",
            "released": "28.80",
        }
        assert doc["seller"]["name_ka"] == "ყავის სახლი"
        assert doc["authorization"]["approved"] is True
        assert sum(Decimal(ln["sum"]) for ln in doc["lines"]) == Decimal("311.20")
        assert "rec_id" not in str(body)
        assert body["equivalents"] == []  # fx off in tests: informational, never required
        # idempotent: syncing again issues nothing new and never renumbers
        async with db.session_scope() as s:
            assert await sync(s, system.ctx.settings) == 0
            rows = (await s.exec(select(ReceiptDocument).where(ReceiptDocument.run_id == run_id))).all()
            assert [r.number for r in rows] == [number]
            assert canonical_hash(rows[0].doc_json) == rows[0].doc_hash

    async def test_card_check_has_its_own_receipt_type(self, system: System) -> None:
        async with _client(system) as api:
            items = (await api.get("/documents", params={"kind": "verification"})).json()["items"]
            assert items
            assert items[0]["amount"] == "0.10"
            assert (await api.get("/documents/TZ-1999-000001")).status_code == 404

    async def test_cached_rate_gives_an_equivalent(self, system: System) -> None:
        system.ctx.settings.fx_provider = "nbg"
        async with db.session_scope() as s:
            today = clock.local(clock.now()).date()
            for r in fx.parse(NBG_BODY):
                s.add(FxRate(rate_date=today, code=r.code, quantity=r.quantity, rate=r.rate))
        await self._completed_purchase(system)
        system.ctx.settings.fx_currencies = ["USD"]
        async with _client(system) as api:
            number = (await api.get("/documents", params={"kind": "payment"})).json()["items"][0]["number"]
            eq = (await api.get(f"/documents/{number}")).json()["equivalents"]
        assert [(e["code"], e["source"]) for e in eq] == [("USD", "NBG")]

    async def test_statement_filters_by_seller_and_card_and_totals(self, system: System) -> None:
        await self._completed_purchase(system)
        async with _client(system) as api:
            facets = (await api.get("/documents")).json()["facets"]
            assert [s["id"] for s in facets["sellers"]] == ["merchant_kava"]
            card = facets["cards"][0]
            st = (
                await api.get("/documents/statement", params={"seller": "merchant_kava", "card": card})
            ).json()
            assert [i["kind"] for i in st["items"]] == ["payment"]
            assert st["totals"] == {
                "count": 1,
                "charged": "311.20",
                "refunded": "0.00",
                "net": "311.20",
                "currency": "GEL",
            }
            assert st["documents"] == []
            full = (await api.get("/documents/statement", params={"full": "true"})).json()
            assert len(full["documents"]) == full["totals"]["count"] == 2  # card check + payment
            assert all(d["integrity"]["valid"] for d in full["documents"])
            other = (await api.get("/documents/statement", params={"seller": "merchant_marcvali"})).json()
            assert other["items"] == []

    async def test_statement_rejects_bad_filters(self, system: System) -> None:
        async with _client(system) as api:
            bad_period = await api.get(
                "/documents/statement", params={"from": "2026-12-03", "to": "2026-12-01"}
            )
            assert bad_period.status_code == 422
            assert (await api.get("/documents", params={"seller": "x' or 1=1"})).status_code == 422
            assert (await api.get("/documents/not-a-number")).status_code == 422
