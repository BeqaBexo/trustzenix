"""ZenixBot (ADR-0009): read-only answers from live facts and curated topics, never secrets, never actions."""

from __future__ import annotations

from collections.abc import AsyncIterator

import httpx
import pytest

from control_plane.assistant.bot import knowledge_answer
from control_plane.assistant.knowledge import search
from control_plane.seed import seed
from tests.harness import System, build_system
from tests.test_api import _client

FACTS = {
    "budget": {"spent": "120.00", "cap": "900.00", "remaining": "780.00", "today_card": "0.00"},
    "agent_stopped": False,
    "mandate": None,
    "pending_approvals": 0,
    "recent_runs": [
        {"id": "run_1", "status": "blocked", "blocked_reason": "policy:decision_binding", "at": "03.12 18:00"}
    ],
}


def test_georgian_stems_find_the_topic() -> None:
    assert search("როგორ მუშაობს შესყიდვის პროცესი?")[0].id == "steps"


def test_budget_question_uses_live_numbers_and_cites_them() -> None:
    a = knowledge_answer("რამდენი დამრჩა ბიუჯეტიდან?", "ka", FACTS)
    assert "780.00" in a.text
    assert a.sources[0]["id"] == "live"


def test_action_requests_are_declined() -> None:
    a = knowledge_answer("please pay for the cart", "en", FACTS)
    assert "can't touch money" in a.text


def test_unknown_question_offers_help_without_inventing() -> None:
    a = knowledge_answer("xyzzy", "en", FACTS)
    assert a.sources == []
    assert "don't have a precise answer" in a.text


@pytest.mark.db
class TestEndpoint:
    @pytest.fixture
    async def api(self, pg: None, migrated: str, tmp_path) -> AsyncIterator[httpx.AsyncClient]:
        system: System = build_system(tmp_path, migrated)
        await seed(system.ctx, system.enter_card)
        async with _client(system) as c:
            yield c

    async def test_answers_from_the_database_without_secrets(self, api: httpx.AsyncClient) -> None:
        r = await api.post("/assistant/ask", json={"question": "How much budget is left?", "lang": "en"})
        assert r.status_code == 200
        body = r.json()
        assert "900.00" in body["answer"]
        assert body["mode"] == "knowledge"
        assert "rec_id" not in str(body)

    async def test_rejects_oversized_or_unknown_input(self, api: httpx.AsyncClient) -> None:
        assert (await api.post("/assistant/ask", json={"question": "x" * 501})).status_code == 422
        assert (await api.post("/assistant/ask", json={"question": "hi", "tool": "pay"})).status_code == 422
