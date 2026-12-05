"""Server-side PDF of the receipt and the dispute pack (spec §8 `?format=pdf`, ADR-0017)."""

from __future__ import annotations

from collections.abc import AsyncIterator

import httpx
import pytest
from fontTools.ttLib import TTFont

from control_plane.audit import pdf
from control_plane.seed import seed
from tests.harness import System, build_system
from tests.test_api import _client, _wait

pytestmark = pytest.mark.db


def test_labels_exist_in_both_languages_and_unknown_glyphs_are_replaced() -> None:
    ka, en = pdf._labels("ka"), pdf._labels("en")
    assert {k for k in ka if k.startswith("pdf.")} == {k for k in en if k.startswith("pdf.")}
    assert pdf.safe("340.00 ₾") == "340.00 GEL"
    assert pdf.safe("ყავა 🙂") == "ყავა ?"


def test_font_covers_georgian() -> None:
    cmap = TTFont(pdf.FONTS / "DejaVuSans.ttf").getBestCmap()
    assert all(c in cmap for c in range(0x10D0, 0x10F1))


@pytest.fixture
async def system(pg: None, migrated: str, tmp_path) -> System:
    sys_ = build_system(tmp_path, migrated)
    assert (await seed(sys_.ctx, sys_.enter_card))["status"] == "active"
    return sys_


@pytest.fixture
async def api(system: System) -> AsyncIterator[httpx.AsyncClient]:
    async with _client(system) as c:
        yield c


async def test_receipt_pdf_in_both_languages(api: httpx.AsyncClient) -> None:
    run_id = (await api.post("/runs", json={"request": "შეუკვეთე 200 ჭიქა", "lang": "ka"})).json()["run_id"]
    await _wait(api, run_id, "paid_hold", "awaiting_approval", "completed", "blocked")
    for lang in ("ka", "en"):
        r = await api.get(f"/receipts/{run_id}", params={"format": "pdf", "lang": lang})
        assert r.status_code == 200
        assert r.headers["content-type"] == "application/pdf"
        assert f"trustzenix-receipt-{run_id}.pdf" in r.headers["content-disposition"]
        assert r.content.startswith(b"%PDF-")
        assert len(r.content) > 5_000  # embedded font subset + content
    assert (await api.get(f"/receipts/{run_id}")).json()["run_id"] == run_id  # JSON stays the default
    bad = await api.get(f"/receipts/{run_id}", params={"format": "docx"})
    assert bad.status_code == 422


async def test_unknown_run_is_404_not_an_empty_pdf(api: httpx.AsyncClient) -> None:
    r = await api.get("/receipts/run_nope", params={"format": "pdf"})
    assert r.status_code == 404
    assert r.headers["content-type"].startswith("application/problem+json")
