"""Runs (spec §8): start the agent in the background, poll or stream the run view."""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator

from fastapi import APIRouter, Request
from fastapi.responses import StreamingResponse
from sqlmodel import col, select

from control_plane import db
from control_plane.agent.runner import execute_run, start_run
from control_plane.api.schemas import StartRun
from control_plane.api.views import run_view
from control_plane.context import get_context
from control_plane.errors import not_found
from control_plane.models import Run
from control_plane.ratelimit import limiter
from control_plane.security import Operator

router = APIRouter(prefix="/runs", tags=["runs"], dependencies=[Operator])
TERMINAL = {"completed", "blocked", "cancelled", "payment_failed", "awaiting_owner"}


@router.post("", status_code=202)
@limiter.limit("10/minute")
async def create(request: Request, body: StartRun) -> dict:
    ctx = get_context()
    run_id = await start_run(ctx, body.request, lang=body.lang)
    task = asyncio.create_task(execute_run(ctx, run_id))
    ctx.background.add(task)
    task.add_done_callback(ctx.background.discard)
    return {"run_id": run_id, "status": "running"}


@router.get("")
async def recent(limit: int = 20) -> dict:
    async with db.session_scope() as s:
        runs = (await s.exec(select(Run).order_by(col(Run.created_at).desc()).limit(min(limit, 100)))).all()
        return {
            "runs": [
                {
                    "run_id": r.id,
                    "status": r.status,
                    "request": r.request_text,
                    "attack": r.attack_scenario,
                    "mode": r.mode,
                    "created_at": r.created_at,
                    "blocked_reason": r.blocked_reason,
                }
                for r in runs
            ]
        }


async def _view(run_id: str) -> dict:
    async with db.session_scope() as s:
        run = await s.get(Run, run_id)
        if run is None:
            raise not_found("run")
        return await run_view(s, run)


@router.get("/{run_id}")
async def get(run_id: str) -> dict:
    return await _view(run_id)


@router.get("/{run_id}/events")
async def events(run_id: str) -> StreamingResponse:
    """SSE: pushes the run view whenever it changes (P1); the UI falls back to polling."""
    await _view(run_id)

    async def stream() -> AsyncIterator[str]:
        last = ""
        for _ in range(600):
            view = await _view(run_id)
            payload = json.dumps(view, default=str, ensure_ascii=False)
            if payload != last:
                last = payload
                yield f"data: {payload}\n\n"
            if view["status"] in TERMINAL:
                return
            await asyncio.sleep(1)

    return StreamingResponse(stream(), media_type="text/event-stream", headers={"Cache-Control": "no-cache"})
