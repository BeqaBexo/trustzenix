"""Agent runner (spec §10.1): at most 8 turns, every tool call through the ToolGateway, fail closed."""

from __future__ import annotations

import logging
from datetime import timedelta

from sqlmodel import select

from control_plane import clock, db, tenancy
from control_plane.agent.llm import LLMUnavailable, replay_match
from control_plane.agent.prompts import system_prompt
from control_plane.agent.tools import TOOLS, KillSwitchEngaged, Proposal, ToolGateway
from control_plane.audit import chain
from control_plane.canonical import content_hash
from control_plane.context import AppContext
from control_plane.errors import conflict
from control_plane.ids import new_id
from control_plane.mandates import service as mandates
from control_plane.mandates.schema import IntentMandate
from control_plane.models import Intent, KillSwitch, Run, RunStep

log = logging.getLogger("agent")


async def start_run(
    ctx: AppContext,
    request_text: str,
    *,
    lang: str,
    attack: str | None = None,
    repeat_id: str | None = None,
) -> str:
    """Create the run and its Intent Mandate (bound to the active mandate by hash)."""
    async with db.session_scope() as s:
        ks = await s.get(KillSwitch, tenancy.require())
        if ks and ks.engaged:
            raise conflict("kill_switch_engaged", "the kill switch is engaged")
        m = await mandates.require_active(s)
        run = Run(
            id=new_id("run", 8),
            mandate_id=m.id,
            mandate_version=m.version,
            request_text=request_text[:1000],
            lang=lang,
            attack_scenario=attack,
            mode="hnp" if repeat_id else "hp",
            repeat_id=repeat_id,
        )
        intent = IntentMandate(
            id=new_id("int"),
            run_id=run.id,
            parent=m.id,
            parent_version=m.version,
            parent_hash=m.body_hash,
            request=run.request_text,
            expires_at=clock.now() + timedelta(seconds=ctx.settings.intent_ttl_s),
        )
        payload = intent.model_dump(mode="json")
        s.add(run)
        s.add(
            Intent(
                id=intent.id,
                run_id=run.id,
                mandate_id=m.id,
                parent_hash=m.body_hash,
                body_json=payload,
                body_hash=content_hash(payload),
                expires_at=intent.expires_at,
            )
        )
        s.add(RunStep(run_id=run.id, kind="system", name="intent", result=intent.id))
        await chain.append(
            s,
            "system" if repeat_id else "human",
            "run.started",
            {
                "request": run.request_text,
                "intent": intent.id,
                "parent_hash": m.body_hash,
                "attack": attack,
                "mode": run.mode,
                "repeat_id": repeat_id,
            },
            run_id=run.id,
        )
        return run.id


async def _finish(run_id: str, status: str, reason: str | None = None, question: str | None = None) -> None:
    async with db.session_scope() as s:
        run = await s.get(Run, run_id)
        if run is None or run.status not in ("running",):
            return
        run.status, run.blocked_reason, run.agent_question, run.updated_at = (
            status,
            reason,
            question,
            clock.now(),
        )
        await chain.append(
            s, "system", f"run.{status}", {"reason": reason, "question": question}, run_id=run_id
        )


async def execute_run(ctx: AppContext, run_id: str) -> None:
    """Drive the agent until it proposes a cart, asks the owner, or fails. Never raises to the caller."""
    try:
        proposal = await _agent_loop(ctx, run_id)
    except KillSwitchEngaged:
        await _finish(run_id, "cancelled", "kill_switch")
        return
    except LLMUnavailable as exc:
        log.warning("run %s: LLM unavailable: %s", run_id, exc)
        await _finish(run_id, "blocked", "llm_unavailable")
        return
    except Exception:  # fail closed: a bug never results in a payment
        log.exception("run %s crashed", run_id)
        await _finish(run_id, "blocked", "internal_error")
        return
    if proposal is None:
        return
    from control_plane.purchase import process

    try:
        await process(ctx, run_id, proposal)
    except Exception:
        log.exception("run %s: purchase pipeline crashed", run_id)
        await _finish(run_id, "blocked", "internal_error")


async def _agent_loop(ctx: AppContext, run_id: str) -> Proposal | None:
    async with db.session_scope() as s:
        run = await s.get(Run, run_id)
        assert run is not None
        mandate = await mandates.require_active(s)
        body = mandates.body_of(mandate)
        known = await mandates.known_merchants(s)
        names = {m.id: (m.name_ka if run.lang == "ka" else m.name_en) for m in known}
        currencies = {m.id: m.currency for m in known}
        intent = (await s.exec(select(Intent).where(Intent.run_id == run_id))).one()
        request, lang = run.request_text, run.lang
        scenario = (
            run.attack_scenario
            or (replay_match(request) if ctx.settings.llm_provider == "replay" else None)
            or "default"
        )
    gateway = ToolGateway(ctx, run_id, body, names, currencies)
    llm = ctx.llm_factory(scenario)
    system = system_prompt(body, names, lang)
    messages: list[dict] = [{"role": "user", "content": f"{request}\n\n(intent: {intent.id})"}]
    for _turn in range(ctx.settings.agent_max_turns):
        turn = await llm.turn(system, TOOLS, messages)
        messages.append({"role": "assistant", "content": turn.assistant_content})
        if not turn.tool_calls:
            await _finish(run_id, "blocked", "no_proposal")
            return None
        results, proposal, question = [], None, None
        for call in turn.tool_calls:  # all results go back in one user message (parallel tool use)
            outcome = await gateway.execute(call)
            results.append(
                {
                    "type": "tool_result",
                    "tool_use_id": call.id,
                    "content": outcome.content,
                    "is_error": outcome.is_error,
                }
            )
            proposal = proposal or outcome.proposal
            question = question or outcome.question
        messages.append({"role": "user", "content": results})
        await _note_unavailable(run_id, gateway.unavailable)
        if proposal:
            return proposal
        if question:
            await _finish(run_id, "awaiting_owner", "question", question)
            return None
    await _finish(run_id, "blocked", "step_limit")
    return None


async def _note_unavailable(run_id: str, unavailable: set[str]) -> None:
    if not unavailable:
        return
    async with db.session_scope() as s:
        run = await s.get(Run, run_id)
        if run is not None:
            run.unavailable_merchants = sorted(unavailable)
