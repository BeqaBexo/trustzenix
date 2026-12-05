"""Which rail the Guard pays with, and with which saved card (ADR-0028 §D). The company's choice is data
(agent setting `payment_rail`); a rail that is not configured is never chosen. The LLM never chooses."""

from __future__ import annotations

from sqlmodel.ext.asyncio.session import AsyncSession

from control_plane.context import AppContext
from control_plane.journal import agent_settings
from control_plane.mandates import service as mandates
from control_plane.models import PlatformSetting, Tenant
from control_plane.payments.base import PaymentProvider

FLITT = "flitt"


class RailUnavailable(Exception):
    pass


def provider(ctx: AppContext, rail: str) -> PaymentProvider:
    if rail == FLITT:
        if ctx.flitt is None:
            raise RailUnavailable(rail)
        return ctx.flitt
    return ctx.payments  # tbc (or its contract double, "mock")


async def chosen(ctx: AppContext, s: AsyncSession) -> str:
    wanted = str(await agent_settings.value(s, "payment_rail", "TBC")).lower()
    return FLITT if wanted == FLITT and ctx.flitt is not None else ctx.payments.name


async def _setting(s: AsyncSession, key: str) -> str | None:
    row = await s.get(PlatformSetting, key)
    return row.value.strip() if row and row.value.strip() else None


async def token(ctx: AppContext, s: AsyncSession, tenant: Tenant, rail: str) -> str | None:
    """The saved card for this rail: the company's mandate card; a demo company on a contract double uses
    the double's built-in test card. None = no way to pay on this rail."""
    mandate = await mandates.active(s)
    if rail == FLITT:
        if mandate is not None and mandate.flitt_token_enc:
            return ctx.decrypt(mandate.flitt_token_enc)
        simulated = ctx.flitt is not None and ctx.flitt.name == "flitt_mock"
        return await _setting(s, "payments.flitt_test_rectoken") if tenant.is_demo and simulated else None
    if mandate is not None and mandate.rec_id_enc:
        return ctx.decrypt(mandate.rec_id_enc)
    if tenant.is_demo and ctx.settings.payment_provider == "mock":
        return await _setting(s, "payments.test_rec_id")
    return None
