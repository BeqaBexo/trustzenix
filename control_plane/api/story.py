"""The demo story (ADR-0028 §E): see it and start it. Only a demo company; the agent's workers do the rest."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends

from control_plane import db
from control_plane.content import service as content
from control_plane.errors import AppError
from control_plane.security import CurrentPrincipal, Operator, Principal, idempotency_key, idempotent
from control_plane.story import service as story

router = APIRouter(prefix="/story", tags=["story"], dependencies=[Operator])


@router.get("")
async def overview() -> dict[str, Any]:
    async with db.session_scope() as s:
        return {"texts": await content.texts(s, "story")} | await story.overview(s)


@router.post("/start")
async def start(who: Principal = CurrentPrincipal, key: str = Depends(idempotency_key)) -> dict[str, Any]:
    async def handler() -> dict[str, Any]:
        try:
            async with db.session_scope() as s:
                return {"request_id": await story.start(s, who.user_id)}
        except story.StoryError as exc:
            raise AppError(exc.status, exc.code, "the story did not start", errors=exc.errors) from exc

    return await idempotent(key, "story-start", {}, handler)
