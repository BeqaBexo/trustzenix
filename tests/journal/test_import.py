"""J6 (Journal spec §10): a clean file, a file with errors and fixes, a file with other column names."""

from __future__ import annotations

import io

import httpx
import pytest
from openpyxl import Workbook, load_workbook

from control_plane.seed import seed
from tests.harness import System, build_system
from tests.identity import csrf, demo_sign_in
from tests.test_api import _client

pytestmark = pytest.mark.db


@pytest.fixture
async def system(pg: None, migrated: str, tmp_path) -> System:  # type: ignore[no-untyped-def]
    sys_ = build_system(tmp_path, migrated)
    await seed(sys_.ctx, sys_.enter_card)
    return sys_


async def _company(c: httpx.AsyncClient, profile: str) -> dict[str, str]:
    slug = next(x["slug"] for x in (await c.get("/companies")).json()["companies"] if x["profile"] == profile)
    return await csrf(c) | {"X-Tenant": slug}


def xlsx(rows: list[list[object]]) -> bytes:
    wb = Workbook()
    for r in rows:
        wb.active.append(r)
    out = io.BytesIO()
    wb.save(out)
    return out.getvalue()


async def _upload(c: httpx.AsyncClient, h: dict[str, str], name: str, data: bytes) -> dict:
    r = await c.post("/imports", files={"file": (name, data)}, headers=h)
    assert r.status_code == 200, r.text
    return r.json()


async def test_a_clean_car_file_from_the_template_becomes_requests(system: System) -> None:
    async with _client(system, auth=False) as c:
        await demo_sign_in(c)
        h = await _company(c, "AUTO_AUCTION_AI")
        template = await c.get("/imports/template", headers=h)
        assert template.status_code == 200
        sheet = load_workbook(io.BytesIO(template.content)).worksheets[0]
        labels = [cell.value for cell in sheet[1]]
        keys = [cell.value for cell in sheet[2]]
        assert "make" in keys
        assert "colors_prefer" in keys
        row = {
            "title": "Camry A-112",
            "priority": "2",
            "make": "Toyota",
            "models": "Camry",
            "market": "US_COPART",
            "year": "2017 - 2020",
            "budget_basis": "BID",
            "budget": "0 - 12000",
            "currency": "USD",
            "run_condition_must": "RUN_AND_DRIVE",
            "primary_damage_exclude": "FLOOD, FIRE",
            "colors_prefer": "თეთრი",
            "quantity": 1,
            "watch_until": "2026-12-19",
            "purchase_mode": "SHOW_ME",
        }
        data = xlsx(
            [labels, keys, ["example"] * len(keys), [row.get(k) for k in keys], [row.get(k) for k in keys]]
        )
        up = await _upload(c, h, "cars.xlsx", data)
        batch = up["batch"]
        assert (batch["rows_total"], batch["rows_valid"]) == (2, 2)  # the key and example rows were skipped
        done = await c.post(f"/imports/{batch['id']}/commit", json={"submit": True}, headers=h)
        assert done.status_code == 200, done.text
        assert len(done.json()["request_ids"]) == 2  # one row = one car request
        listed = (await c.get("/journal", headers=h)).json()["items"]
        assert {r["status"] for r in listed} == {"SUBMITTED"}
        again = await _upload(c, h, "cars.xlsx", data)
        assert again["duplicate_of"] == batch["id"]  # the same file is flagged, not silently imported twice


async def test_errors_are_shown_per_cell_and_fixed_with_a_proposal(system: System) -> None:
    async with _client(system, auth=False) as c:
        await demo_sign_in(c)
        h = await _company(c, "FASHION_DISCOUNT")
        rows = [
            [
                "დასახელება",
                "ბრენდი — სავალდ.",
                "კატეგორია",
                "ზომები × რაოდენობა",
                "მდგომარეობა",
                "მაქს. ფასი ერთეულზე (₾)",
            ],
            ["Nike Air Max 90", "Nkie", "FOOTWEAR", "40:3, 41:3", "NEW_ORIGINAL", "250"],
            ["Adidas Samba", "Adidas", "FOOTWEAR", "40-3", "NEW_ORIGINAL", "220 ₾"],
            ["Puma Suede", "Puma", "FOOTWEAR", "42:2", "NEW_ORIGINAL", "180"],
        ]
        batch = (await _upload(c, h, "spring.xlsx", xlsx(rows)))["batch"]
        assert batch["mapping"]["ბრენდი — სავალდ."] == "brand:must"
        bad = (await c.get(f"/imports/{batch['id']}?only_errors=true", headers=h)).json()["rows"]
        by_row = {r["row_no"]: r for r in bad}
        assert by_row[1]["errors"]["brand"] == "unknown_option"
        assert by_row[1]["fixes"]["brand"] == {"Nike": "must"}  # "Nkie" → Nike, proposed, not applied
        assert by_row[2]["errors"]["size_run"] == "bad_size_run"
        fixed = await c.patch(
            f"/imports/{batch['id']}/rows/1", json={"edits": {"brand": {"Nike": "must"}}}, headers=h
        )
        assert fixed.json()["row"]["errors"] == {}
        header = {
            "title": "გაზაფხული 2027",
            "need_by": "2027-02-15",
            "purchase_mode": "SHOW_ME",
            "priority": "3",
        }
        done = await c.post(f"/imports/{batch['id']}/commit", json={"fields": header}, headers=h)
        assert done.status_code == 200, done.text
        assert done.json()["batch"]["rows_skipped"] == 1  # the row with errors was left out, and counted
        req = (await c.get(f"/requests/{done.json()['request_ids'][0]}", headers=h)).json()
        assert [line["name"] for line in req["lines"]] == ["Nike Air Max 90", "Puma Suede"]
        events = [
            e["type"] for e in (await c.get(f"/requests/{req['id']}/events", headers=h)).json()["items"]
        ]
        assert "import_committed" in events


async def test_other_column_names_are_mapped_and_remembered(system: System) -> None:
    async with _client(system, auth=False) as c:
        await demo_sign_in(c)
        h = await _company(c, "IMPORT_LANDED_COST")
        csv_text = (
            "Name,Qty,Unit,Quality,Max price,Currency,Pieces in box\nCoca-Cola 2L,10 ც,BOX,NEW,4.20,GEL,6\n"
        )
        batch = (await _upload(c, h, "list.csv", csv_text.encode()))["batch"]
        assert batch["mapping"]["Qty"] == "quantity"
        assert batch["mapping"]["Max price"] is None  # not a known name: the person chooses
        mapped = await c.put(
            f"/imports/{batch['id']}/mapping",
            json={
                "mapping": {
                    "Max price": "max_unit_price",
                    "Pieces in box": "pack_size",
                    "Quality": "quality_grade:must",
                }
            },
            headers=h,
        )
        assert mapped.json()["batch"]["rows_valid"] == 1
        second = (await _upload(c, h, "list2.csv", csv_text.replace("Coca-Cola", "Fanta").encode()))["batch"]
        assert second["mapping"]["Max price"] == "max_unit_price"  # remembered for this company
        assert second["rows_valid"] == 1


def test_numbers_from_excel_cells_stay_plain() -> None:
    from control_plane.journal.importer import _number

    assert _number(250) == ("250", False)
    assert _number(4.2) == ("4.2", False)
    assert _number("1 000,5") == ("1000.5", False)  # separators are not a correction to confirm
    assert _number("10 ც") == ("10", True)
