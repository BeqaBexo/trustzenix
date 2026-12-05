"""US-16 repeat orders (Human-Not-Present). Creating one grants the agent standing authority: step-up."""

from __future__ import annotations

from decimal import Decimal
from typing import Literal

from fastapi import APIRouter
from pydantic import BaseModel, Field

from control_plane import db
from control_plane.context import get_context
from control_plane.money import to_minor
from control_plane.repeat import service as repeat
from control_plane.security import CurrentPrincipal, Operator, Principal, ensure_step_up

router = APIRouter(prefix="/repeat-orders", tags=["repeat orders"])


class RepeatIn(BaseModel):
    model_config = {"extra": "forbid"}
    request: str = Field(min_length=2, max_length=300)
    lang: Literal["ka", "en"] = "ka"
    weekdays: list[int] = Field(min_length=1, max_length=7)
    at_time: str = Field(pattern=r"^([01]\d|2[0-3]):[0-5]\d$")
    max_total: Decimal = Field(gt=0, max_digits=10, decimal_places=2)


class ActiveIn(BaseModel):
    model_config = {"extra": "forbid"}
    active: bool


@router.get("", dependencies=[Operator])
async def list_orders() -> dict:
    async with db.session_scope() as s:
        return {"orders": await repeat.listing(s)}


@router.post("")
async def create(body: RepeatIn, who: Principal = CurrentPrincipal) -> dict:
    ensure_step_up(who)
    async with db.session_scope() as s:
        order = await repeat.create(
            s, body.request, body.lang, body.weekdays, body.at_time, to_minor(body.max_total)
        )
        return repeat.view(order)


@router.post("/{order_id}/active")
async def set_active(order_id: str, body: ActiveIn, who: Principal = CurrentPrincipal) -> dict:
    if body.active:  # resuming gives the authority back
        ensure_step_up(who)
    async with db.session_scope() as s:
        return repeat.view(await repeat.set_active(s, order_id, body.active))


@router.delete("/{order_id}", dependencies=[Operator])
async def delete(order_id: str) -> dict:
    async with db.session_scope() as s:
        await repeat.delete(s, order_id)
    return {"deleted": order_id}


@router.post("/{order_id}/run", status_code=202, dependencies=[Operator])
async def run_now(order_id: str) -> dict:
    import asyncio

    from control_plane.agent.runner import execute_run

    ctx = get_context()
    run_id = await repeat.run_now(ctx, order_id)
    task = asyncio.create_task(execute_run(ctx, run_id))
    ctx.background.add(task)
    task.add_done_callback(ctx.background.discard)
    return {"run_id": run_id, "status": "running"}
