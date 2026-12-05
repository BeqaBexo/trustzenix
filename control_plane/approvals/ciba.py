"""TBC ID CIBA approval channel (spec §2.3, US-17; ADR-0017).

The owner approves a cart in the bank's app instead of our screen. Contract (developers.tbcbank.ge,
Identity Assurance, polling only):
    POST /psd2/openbanking/oauth/bc-authorization  client_id, scope=openid, login_hint={...}, binding_message
        → auth_req_id, expires_in, interval
    POST /openbanking/oauth/token  grant_type=urn:openid:params:grant-type:ciba, client_id, auth_req_id

The bank call never runs inside a DB transaction; the outcome is applied in a fresh transaction that re-locks
the approval and checks it is still the same pending request. Any unknown answer leaves it pending (fail
closed): only an explicit token approves, only access_denied rejects.
"""

from __future__ import annotations

import hashlib
import json
import logging
from dataclasses import dataclass
from datetime import timedelta

import httpx
from sqlmodel import select
from sqlmodel.ext.asyncio.session import AsyncSession

from control_plane import clock, db, tenancy
from control_plane.audit import chain
from control_plane.context import AppContext
from control_plane.errors import AppError, not_found
from control_plane.models import Approval, Cart, Merchant, NotificationPrefs, Plan, Run, Tenant
from control_plane.money import fmt_gel

log = logging.getLogger("ciba")
GRANT = "urn:openid:params:grant-type:ciba"
CHANNEL = "ciba_mock"
SLOW_DOWN_STEP_S = 5  # CIBA Core §11: on slow_down, add 5 s to the interval


class CibaUnavailable(Exception):
    """Transport failure or an answer we do not understand: try again later, decide nothing."""


@dataclass(frozen=True)
class Started:
    auth_req_id: str
    expires_in: int
    interval: int


class CibaClient:
    def __init__(
        self,
        *,
        base_url: str,
        client_id: str,
        timeout_s: float = 10.0,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self._http = httpx.AsyncClient(base_url=base_url, timeout=timeout_s, transport=transport)
        self._client_id = client_id

    async def aclose(self) -> None:
        await self._http.aclose()

    async def authorize(self, login_hint: dict[str, str], binding_message: str, locale: str) -> Started:
        form = {
            "client_id": self._client_id,
            "scope": "openid",
            "login_hint": json.dumps(login_hint),
            "binding_message": binding_message,
            "ui_locales": locale,
        }
        try:
            r = await self._http.post("/psd2/openbanking/oauth/bc-authorization", data=form)
            body = r.json()
        except (httpx.HTTPError, ValueError) as exc:
            raise CibaUnavailable(str(exc)) from exc
        if r.status_code != 200 or not isinstance(body.get("auth_req_id"), str):
            raise CibaUnavailable(
                f"bc-authorization {r.status_code}: {body.get('error') or body.get('title')}"
            )
        return Started(
            body["auth_req_id"], int(body.get("expires_in", 180)), max(1, int(body.get("interval", 5)))
        )

    async def poll(self, auth_req_id: str) -> tuple[str, str | None]:
        """→ (approved | pending | slow_down | denied | expired, id_token)."""
        form = {"grant_type": GRANT, "client_id": self._client_id, "auth_req_id": auth_req_id}
        try:
            r = await self._http.post("/openbanking/oauth/token", data=form)
            body = r.json()
        except (httpx.HTTPError, ValueError) as exc:
            raise CibaUnavailable(str(exc)) from exc
        if r.status_code == 200 and body.get("access_token"):
            return "approved", body.get("id_token")
        state = {
            "authorization_pending": "pending",
            "slow_down": "slow_down",
            "access_denied": "denied",
            "expired_token": "expired",
        }.get(body.get("error", ""))
        if state is None:
            raise CibaUnavailable(f"token {r.status_code}: {body.get('error')}")
        return state, None


def binding_code(cart_hash: str) -> str:
    """Short code shown in our UI and in the bank app, so the owner can match them (binding_message)."""
    return cart_hash.removeprefix("sha256:")[:6].upper()


async def _login_hint(ctx: AppContext, s) -> dict[str, str]:
    configured = ctx.settings.ciba_login_hint.strip()
    if configured.startswith("PNOGE-"):
        return {"personal_number": configured}
    if configured:
        return {"msisdn": configured}
    prefs = await s.get(NotificationPrefs, tenancy.require())
    if prefs and prefs.phone and prefs.phone_verified:
        return {"msisdn": prefs.phone}
    raise AppError(409, "ciba_no_login_hint", "verify a phone number first: the bank finds you by it")


async def _plan_allows(s) -> bool:
    tenant = await s.get(Tenant, tenancy.require())
    plan = await s.get(Plan, tenant.plan_id) if tenant else None
    return bool(plan and CHANNEL in plan.limits_json.get("approval_channels", []))


async def _prepare(ctx: AppContext, approval_id: str) -> tuple[dict[str, str], str, str] | dict:
    async with db.session_scope() as s:
        a = await s.get(Approval, approval_id)
        if a is None:
            raise not_found("approval")
        if a.status != "pending":
            raise AppError(409, "approval_not_pending", f"approval is {a.status}")
        if a.ciba_auth_req_id and a.ciba_expires_at and a.ciba_expires_at > clock.now():
            return view(a)  # already sent to the bank app: idempotent
        if not await _plan_allows(s):
            raise AppError(403, "plan_channel", "the bank-app approval channel is not in your plan")
        cart = await s.get(Cart, a.cart_id)
        run = await s.get(Run, a.run_id)
        assert cart is not None
        merchant = await s.get(Merchant, cart.merchant_id)
        code = binding_code(cart.cart_hash)
        lang = run.lang if run else "ka"
        name = (merchant.name_en if lang == "en" else merchant.name_ka) if merchant else cart.merchant_id
        message = f"TrustZenix · {name} · {fmt_gel(cart.total_minor)} · {code}"
        return await _login_hint(ctx, s), message, lang


async def start(ctx: AppContext, approval_id: str) -> dict:
    """Send the approval to the bank app. The bank is called with no transaction open."""
    if ctx.ciba is None:
        raise AppError(404, "ciba_disabled", "the bank-app channel is not configured")
    prepared = await _prepare(ctx, approval_id)
    if isinstance(prepared, dict):
        return prepared
    hint, message, lang = prepared
    try:
        started = await ctx.ciba.authorize(hint, message, lang)
    except CibaUnavailable as exc:
        async with db.session_scope() as s:
            await chain.append(
                s, "system", "approval.ciba_failed", {"approval_id": approval_id, "error": str(exc)[:200]}
            )
        raise AppError(
            503, "ciba_unavailable", "the bank app could not be reached; approve here instead"
        ) from exc
    async with db.session_scope() as s:
        a = await s.get(Approval, approval_id, with_for_update=True)
        assert a is not None
        a.ciba_auth_req_id = started.auth_req_id
        a.ciba_interval_s = started.interval
        a.ciba_next_poll_at = clock.now() + timedelta(seconds=started.interval)
        a.ciba_expires_at = min(a.expires_at, clock.now() + timedelta(seconds=started.expires_in))
        await chain.append(
            s,
            "policy",
            "approval.ciba_sent",
            {"approval_id": approval_id, "binding": message, "login_hint": next(iter(hint))},
            run_id=a.run_id,
        )
        return view(a)


def view(a: Approval) -> dict:
    return {
        "approval_id": a.id,
        "status": a.status,
        "sent": bool(a.ciba_auth_req_id),
        "expires_at": a.ciba_expires_at.isoformat() if a.ciba_expires_at else None,
    }


async def card_block(ctx: AppContext, s: AsyncSession, approval: Approval, cart_hash: str) -> dict | None:
    """What the approval card shows for the bank-app channel; None when it is not available."""
    if ctx.ciba is None or not await _plan_allows(s):
        return None
    return view(approval) | {"code": binding_code(cart_hash), "app_url": ctx.settings.ciba_app_url}


async def _apply(
    ctx: AppContext, approval_id: str, auth_req_id: str, outcome: str, id_token: str | None
) -> str | None:
    """Apply a bank answer if the approval is still the same pending request; returns the cart id to pay."""
    from control_plane.approvals import service as approvals

    async with db.session_scope() as s:
        a = await s.get(Approval, approval_id, with_for_update=True)
        if a is None or a.status != "pending" or a.ciba_auth_req_id != auth_req_id:
            return None  # decided elsewhere meanwhile (web, Telegram, expiry)
        if outcome == "pending":
            a.ciba_next_poll_at = clock.now() + timedelta(seconds=a.ciba_interval_s or 5)
            return None
        if outcome == "slow_down":
            a.ciba_interval_s = (a.ciba_interval_s or 5) + SLOW_DOWN_STEP_S
            a.ciba_next_poll_at = clock.now() + timedelta(seconds=a.ciba_interval_s)
            return None
        if outcome == "denied":
            await approvals.reject(s, approval_id, "rejected_in_bank_app", channel=CHANNEL)
            return None
        if outcome == "expired":
            a.ciba_auth_req_id, a.ciba_next_poll_at = (
                None,
                None,
            )  # the web card stays usable until its own expiry
            await chain.append(
                s, "system", "approval.ciba_expired", {"approval_id": approval_id}, run_id=a.run_id
            )
            return None
        token_hash = "sha256:" + hashlib.sha256((id_token or "").encode()).hexdigest()
        await chain.append(
            s,
            "human",
            "approval.ciba_confirmed",
            {"approval_id": approval_id, "id_token": token_hash, "acr": "bank_app"},
            run_id=a.run_id,
        )
        return (await approvals.approve(ctx, s, approval_id, channel=CHANNEL)).cart_id


async def poll_once(ctx: AppContext, approval_id: str) -> dict:
    """Ask the bank once (respecting its interval) and apply the answer; then pay outside the transaction."""
    from control_plane.purchase import pay_after_approval

    async with db.session_scope() as s:
        a = await s.get(Approval, approval_id)
        if a is None:
            raise not_found("approval")
        due = (
            ctx.ciba is not None
            and a.status == "pending"
            and a.ciba_auth_req_id is not None
            and (a.ciba_next_poll_at is None or a.ciba_next_poll_at <= clock.now())
        )
        auth_req_id = a.ciba_auth_req_id
    if due and auth_req_id and ctx.ciba is not None:
        try:
            outcome, id_token = await ctx.ciba.poll(auth_req_id)
        except CibaUnavailable as exc:
            log.warning("ciba poll %s: %s", approval_id, exc)
            outcome, id_token = "pending", None
        cart_id = await _apply(ctx, approval_id, auth_req_id, outcome, id_token)
        if cart_id:
            await pay_after_approval(ctx, cart_id)  # policy re-check before any money moves
    async with db.session_scope() as s:
        a = await s.get(Approval, approval_id)
        assert a is not None
        return view(a)


async def poll_pending(ctx: AppContext) -> int:
    """Reconciler pass: start auto-channel approvals and poll the ones waiting in the bank app."""
    if ctx.ciba is None:
        return 0
    async with db.session_scope() as s:
        rows = (
            await s.exec(select(Approval).where(Approval.status == "pending", Approval.channel == CHANNEL))
        ).all()
        todo = [(a.id, a.ciba_auth_req_id is None) for a in rows]
    for approval_id, unsent in todo:
        try:
            await (start(ctx, approval_id) if unsent else poll_once(ctx, approval_id))
        except AppError as exc:
            log.info("ciba %s: %s", approval_id, exc.code)
    return len(todo)


__all__ = ["CibaClient", "CibaUnavailable", "binding_code", "poll_once", "poll_pending", "start", "view"]
