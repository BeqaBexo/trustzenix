# ruff: noqa: F811 — the shared `system` fixture is imported
"""ADR-0029: the protection check attacks today's flow at each layer; every attack is stopped and the run is
audited. A probe that cannot prove protection counts as not stopped (fail closed)."""

from __future__ import annotations

import pytest

from control_plane.attacks import checks
from tests.guard.test_guard_service import system  # noqa: F401
from tests.harness import System
from tests.identity import demo_sign_in
from tests.journal.test_agent import _company
from tests.test_api import _client


async def test_every_probe_is_stopped_by_its_layer() -> None:
    results = await checks.run(list(checks.PROBES))
    assert all(r.stopped for r in results), [r for r in results if not r.stopped]
    assert {r.layer for r in results} >= {"quarantine", "analyst_veto", "revalidation", "limits"}


async def test_a_probe_that_breaks_counts_as_not_stopped(monkeypatch: pytest.MonkeyPatch) -> None:
    async def broken() -> checks.Result:
        raise RuntimeError("boom")

    monkeypatch.setitem(checks.PROBES, "injection", broken)
    (result,) = await checks.run(["injection"])
    assert (result.stopped, result.layer) == (False, "error")


@pytest.mark.db
async def test_the_screen_runs_the_checks_from_the_database_and_audits(system: System) -> None:
    async with _client(system, auth=False) as c:
        await demo_sign_in(c)
        h, _tid = await _company(c, "FASHION_DISCOUNT")
        first = (await c.get("/security/checks", headers=h)).json()
        assert first["checks"] == list(checks.PROBES)
        assert first["last"] is None
        assert first["texts"]["sc.c.injection"]["ka"]
        ran = (await c.post("/security/checks/run", headers=h)).json()["results"]
        assert all(r["stopped"] for r in ran)
        last = (await c.get("/security/checks", headers=h)).json()["last"]
        assert (last["stopped"], last["total"], last["failed"]) == (len(ran), len(ran), [])
