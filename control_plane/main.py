"""FastAPI application (spec §5.1, §8). Run: uvicorn control_plane.main:app --port 8000"""

from __future__ import annotations

import asyncio
import logging
import sys
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from slowapi.errors import RateLimitExceeded

from control_plane import db
from control_plane.api import (
    account,
    activity,
    approvals,
    assistant,
    attacks,
    audit,
    auth,
    documents,
    industry,
    journal,
    mandates,
    merchants,
    overview,
    payments,
    protection,
    recipients,
    repeat,
    runs,
    story,
    system,
    tbc_callback,
    wallet,
)
from control_plane.api import guard as guard_api
from control_plane.api import home as home_api
from control_plane.api import notifications as notifications_api
from control_plane.config import get_settings
from control_plane.context import AppContext, build_context, set_context
from control_plane.errors import AppError, app_error_handler, problem
from control_plane.fx import rates as fx_rates
from control_plane.guard import worker as guard_worker
from control_plane.identity import cleanup as demo_cleanup
from control_plane.identity.infrastructure import web as identity_web
from control_plane.journal import agent as journal_agent
from control_plane.merchant_import import service as hosted
from control_plane.notify import email_worker, telegram_worker
from control_plane.payments.reconciler import run_forever
from control_plane.ratelimit import limiter
from control_plane.security import secure_cookies

if sys.platform == "win32":  # async psycopg needs the selector loop on Windows (Docker/Linux unaffected)
    asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())

log = logging.getLogger("trustzenix")
SECURITY_HEADERS = {
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",
    "Referrer-Policy": "no-referrer",
    "Permissions-Policy": "camera=(), microphone=(), geolocation=()",
}


def create_app(ctx: AppContext | None = None, *, reconciler: bool = True) -> FastAPI:
    settings = ctx.settings if ctx else get_settings()

    @asynccontextmanager
    async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
        db.configure(settings.database_url)
        await db.check_role_is_safe()  # fail closed: RLS must apply to this connection (ADR-0020)
        if not settings.demo_mode and settings.database_owner_url.get_secret_value():
            raise RuntimeError("DATABASE_OWNER_URL is for the migration job only; unset it for the server")
        if (
            settings.demo_mode and not settings.payments_are_test
        ):  # ADR-0021 §3: 999999 never meets real money
            raise RuntimeError(
                "DEMO_MODE=true needs test payments (mock or TBC's test host); refusing to start"
            )
        context = ctx or build_context(settings)
        set_context(context)
        await hosted.load_hosted(context)  # CSV merchants come back after a restart (ADR-0013)
        if context.solana is not None:  # system keys, localnet mint, cluster guard (ADR-0016)
            from control_plane.rails.solana import ops as solana_ops

            await solana_ops.bootstrap(context)
        tasks: list[asyncio.Task] = []
        if reconciler:  # background loops: reconciler always, Telegram only when configured (ADR-0012)
            tasks = [
                asyncio.create_task(run_forever(context)),
                asyncio.create_task(fx_rates.run_daily(context.settings)),  # NBG rates once a day (ADR-0014)
                asyncio.create_task(demo_cleanup.run_forever()),  # visitors' demo companies (ADR-0021 §3)
                asyncio.create_task(
                    journal_agent.run_forever(context)
                ),  # the journal agent (ADR-0023 item 4)
                asyncio.create_task(guard_worker.run_forever(context)),  # 110/120 (ADR-0024)
                asyncio.create_task(
                    email_worker.run_forever(context.settings)
                ),  # recipients' e-mail (item 7)
                *telegram_worker.start(context),
            ]
        log.info(
            "TrustZenix control plane up (payment=%s, llm=%s, demo=%s)",
            settings.payment_provider,
            settings.llm_provider,
            settings.demo_mode,
        )
        yield
        for task in tasks:
            task.cancel()
        await db.dispose()

    app = FastAPI(
        title="TrustZenix Control Plane",
        version="1.0.0",
        lifespan=lifespan,
        description="Agent Trust Layer — the LLM advises, code decides. Test environment: no real money.",
    )
    app.state.limiter = limiter
    app.add_middleware(
        CORSMiddleware,
        allow_origins=settings.cors_origins,
        allow_credentials=True,
        allow_methods=["GET", "POST", "PUT"],
        allow_headers=["Content-Type", "Idempotency-Key", "X-Requested-With", "Authorization", "X-Tenant"],
    )

    @app.middleware("http")
    async def security_headers(request: Request, call_next):
        response = await call_next(request)
        response.headers.update(SECURITY_HEADERS)
        response.headers["X-Environment"] = "test" if settings.demo_mode else "production"
        if secure_cookies(settings):  # HTTPS deployments: browsers keep to HTTPS for a year
            response.headers["Strict-Transport-Security"] = "max-age=31536000; includeSubDomains"
        return response

    app.add_exception_handler(AppError, app_error_handler)  # type: ignore[arg-type]

    @app.exception_handler(RequestValidationError)
    async def _validation(_request: Request, exc: RequestValidationError) -> JSONResponse:
        errors = [{"loc": list(e["loc"]), "msg": e["msg"]} for e in exc.errors()]
        return problem(422, "validation_error", "request body is invalid", errors=errors)

    @app.exception_handler(RateLimitExceeded)
    async def _rate(_request: Request, _exc: RateLimitExceeded) -> JSONResponse:
        return problem(429, "rate_limited", "too many requests")

    @app.exception_handler(Exception)
    async def _crash(_request: Request, exc: Exception) -> JSONResponse:
        log.exception("unhandled error", exc_info=exc)
        return problem(500, "internal_error", "something went wrong; no money was moved")

    for router in (
        auth.router,
        identity_web.router,
        account.router,
        assistant.router,
        overview.router,
        industry.router,
        journal.router,
        guard_api.router,
        home_api.router,
        notifications_api.router,
        recipients.router,
        activity.router,
        mandates.router,
        merchants.router,
        runs.router,
        approvals.router,
        payments.router,
        tbc_callback.router,
        audit.router,
        documents.router,
        attacks.router,
        protection.router,
        story.router,
        system.router,
        wallet.router,
        repeat.router,
    ):
        app.include_router(router)
    return app


app = create_app()
