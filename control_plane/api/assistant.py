"""ZenixBot endpoint (ADR-0009): read-only Q&A. Facts are read in a closed session before any LLM call."""

from __future__ import annotations

import logging

from fastapi import APIRouter, Request

from control_plane import db
from control_plane.agent.llm import LLMUnavailable
from control_plane.api.schemas import AskIn
from control_plane.assistant import facts as live
from control_plane.assistant.bot import AssistantLLM, knowledge_answer
from control_plane.context import get_context
from control_plane.ratelimit import limiter
from control_plane.security import Operator

router = APIRouter(tags=["assistant"], dependencies=[Operator])
log = logging.getLogger("trustzenix.assistant")
_llm: AssistantLLM | None = None


def _assistant_llm() -> AssistantLLM | None:
    global _llm
    settings = get_context().settings
    if settings.llm_provider != "anthropic":
        return None
    if _llm is None:
        _llm = AssistantLLM(settings)
    return _llm


@router.post("/assistant/ask")
@limiter.limit("20/minute")
async def ask(request: Request, body: AskIn) -> dict:
    async with db.session_scope() as s:
        facts = await live.gather(s)
    llm = _assistant_llm()
    if llm:
        try:
            return (await llm.ask(body.question, body.lang, facts)).as_dict()
        except LLMUnavailable as exc:
            log.warning("assistant LLM unavailable, answering from knowledge: %s", exc)
    return knowledge_answer(body.question, body.lang, facts).as_dict()
