"""Single-use payment tokens = Payment Mandates (spec §6.3, §10.5). Bound to amount, payee and cart hash."""

from __future__ import annotations

from datetime import timedelta

from sqlalchemy import update
from sqlmodel import col
from sqlmodel.ext.asyncio.session import AsyncSession

from control_plane import clock
from control_plane.canonical import content_hash
from control_plane.ids import new_id
from control_plane.mandates.schema import PaymentMandate
from control_plane.models import Cart, PaymentToken
from control_plane.money import to_major


class TokenRejected(Exception):
    """Used, revoked or expired token: a replay. Nothing is sent to the bank."""


def issue(s: AsyncSession, cart: Cart, mandate_id: str, ttl_s: int, *, human_present: bool) -> PaymentToken:
    expires = clock.now() + timedelta(seconds=ttl_s)
    token_id = new_id("ptk_once", 16)
    body = PaymentMandate(
        id=new_id("pay"),
        cart=cart.id,
        cart_hash=cart.cart_hash,
        amount=to_major(cart.total_minor),
        payee=cart.payee,
        mandate_id=mandate_id,
        expires_at=expires,
        human_present=human_present,
    )
    token = PaymentToken(
        id=token_id,
        cart_id=cart.id,
        cart_hash=cart.cart_hash,
        mandate_id=mandate_id,
        amount_minor=cart.total_minor,
        payee=cart.payee,
        body_json=body.model_dump(mode="json") | {"hash": content_hash(body.model_dump(mode="json"))},
        expires_at=expires,
    )
    s.add(token)
    return token


async def consume(s: AsyncSession, token_id: str, *, cart: Cart) -> None:
    """Atomic: UPDATE … WHERE used_at IS NULL AND revoked_at IS NULL AND expires_at > now. 0 rows → replay."""
    now = clock.now()
    result = await s.execute(
        update(PaymentToken)
        .where(
            col(PaymentToken.id) == token_id,
            col(PaymentToken.used_at).is_(None),
            col(PaymentToken.revoked_at).is_(None),
            col(PaymentToken.expires_at) > now,
            col(PaymentToken.cart_hash) == cart.cart_hash,
            col(PaymentToken.amount_minor) == cart.total_minor,
            col(PaymentToken.payee) == cart.payee,
        )
        .values(used_at=now)
    )
    if result.rowcount != 1:  # type: ignore[attr-defined]
        raise TokenRejected(token_id)


async def revoke_open(s: AsyncSession) -> int:
    result = await s.execute(
        update(PaymentToken)
        .where(col(PaymentToken.used_at).is_(None), col(PaymentToken.revoked_at).is_(None))
        .values(revoked_at=clock.now())
    )
    return int(result.rowcount)  # type: ignore[attr-defined]
