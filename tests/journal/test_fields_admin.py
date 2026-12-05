"""ADR-0023 item 2: suggest existing fields, add (shared or company-only), hide, require — per company."""

from __future__ import annotations

import httpx
import pytest

from control_plane.journal.fields import similarity
from control_plane.journal.models import FieldDefinition
from control_plane.seed import seed
from tests.harness import System, build_system
from tests.identity import csrf, demo_sign_in
from tests.test_api import _client

pytestmark = pytest.mark.db


def test_similarity_prefers_exact_then_contained_then_shared_stems() -> None:
    d = FieldDefinition(
        key="colors", value_type="multi", label_ka="ფერი", label_en="Color", import_aliases=["ფერი"]
    )
    assert similarity("ფერი", d) == 1.0
    assert similarity("color", d) == 1.0
    assert similarity("ძარის ფერი", d) == 0.85
    assert similarity("ძრავი", d) == 0.0


@pytest.fixture
async def system(pg: None, migrated: str, tmp_path) -> System:  # type: ignore[no-untyped-def]
    sys_ = build_system(tmp_path, migrated)
    await seed(sys_.ctx, sys_.enter_card)
    return sys_


async def _company(c: httpx.AsyncClient, profile: str) -> dict[str, str]:
    slug = next(x["slug"] for x in (await c.get("/companies")).json()["companies"] if x["profile"] == profile)
    return await csrf(c) | {"X-Tenant": slug}


async def test_a_company_reuses_or_creates_fields_for_its_journal(system: System) -> None:
    async with _client(system, auth=False) as c, _client(system, auth=False) as other:
        await demo_sign_in(c)
        await demo_sign_in(other)
        dress = await _company(c, "FASHION_DISCOUNT")
        found = (await c.post("/journal/fields/suggest", json={"text": "გარბენი"}, headers=dress)).json()[
            "items"
        ]
        assert found[0]["key"] == "odometer_max_km"  # used by AUTO_IMPORT; Dressup may reuse it
        assert not found[0]["already_used"]
        used = (await c.post("/journal/fields/suggest", json={"text": "ფერი"}, headers=dress)).json()["items"]
        assert used[0]["already_used"]  # colors are already on Dressup's lines
        added = await c.post(
            "/journal/fields", json={"field_key": "odometer_max_km", "scope": "line"}, headers=dress
        )
        assert added.status_code == 200, added.text
        new = {"value_type": "text", "label_ka": "ქსოვილის შემადგენლობა", "label_en": "Fabric composition"}
        own = await c.post("/journal/fields", json={"definition": new, "scope": "line"}, headers=dress)
        own_key = own.json()["key"]
        assert own_key.startswith("x")
        hidden = await c.put("/journal/fields/gender", json={"visible": False}, headers=dress)
        assert hidden.status_code == 200
        assert (
            await c.put("/journal/fields/title", json={"required": False}, headers=dress)
        ).status_code == 422
        schema = (await c.get("/journal/schema", headers=dress)).json()
        keys = {f["key"] for f in schema["fields"]}
        assert {"odometer_max_km", own_key} <= keys
        assert "gender" not in keys
        assert (
            await c.delete("/journal/fields/name", headers=dress)
        ).status_code == 409  # template: hide instead
        assert (await c.delete(f"/journal/fields/{own_key}", headers=dress)).status_code == 200
        theirs = await _company(other, "FASHION_DISCOUNT")
        their_keys = {f["key"] for f in (await other.get("/journal/schema", headers=theirs)).json()["fields"]}
        assert "odometer_max_km" not in their_keys  # another company's form is untouched
        assert "gender" in their_keys
        search = (
            await other.post("/journal/fields/suggest", json={"text": "Fabric composition"}, headers=theirs)
        ).json()
        assert all(not i["own"] for i in search["items"])  # a company's own definitions stay private
