"""Attack Lab (spec §12, US-09). DEMO_MODE only."""

from __future__ import annotations

from typing import Literal

from fastapi import APIRouter
from sqlmodel import col, select

from control_plane import db
from control_plane.attacks.scenarios import SCENARIOS, result, run_attack
from control_plane.context import get_context
from control_plane.models import Run
from control_plane.security import Operator

router = APIRouter(prefix="/attacks", tags=["attacks"], dependencies=[Operator])


@router.get("")
async def list_scenarios() -> dict:
    out = []
    for name, meta in SCENARIOS.items():
        async with db.session_scope() as s:
            last = (
                await s.exec(
                    select(Run)
                    .where(Run.attack_scenario == name)
                    .order_by(col(Run.created_at).desc())
                    .limit(1)
                )
            ).first()
        out.append({"scenario": name, **meta, "last": await result(last.id, name) if last else None})
    return {"scenarios": out}


@router.post("/{scenario}/run")
async def run(scenario: str, lang: Literal["ka", "en"] = "ka") -> dict:
    return await run_attack(get_context(), scenario, lang)
