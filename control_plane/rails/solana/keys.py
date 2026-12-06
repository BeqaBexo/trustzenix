"""Sealed keys in `wallet_keys` (spec-solana §2.3). Only public keys leave this module in plain form."""

from __future__ import annotations

from solders.keypair import Keypair
from solders.pubkey import Pubkey
from sqlmodel import col, select
from sqlmodel.ext.asyncio.session import AsyncSession

from control_plane import clock
from control_plane.models import WalletKey
from control_plane.rails.solana.vault import Sealed, WalletVault

SYSTEM_KINDS = ("fee_payer", "escrow", "faucet", "payee")  # payee: the demo payee of Guard purchases
USER_KINDS = ("agent", "managed")


async def _row(s: AsyncSession, kind: str, user_id: str | None) -> WalletKey | None:
    q = select(WalletKey).where(WalletKey.kind == kind, col(WalletKey.destroyed_at).is_(None))
    q = (
        q.where(col(WalletKey.user_id).is_(None))
        if user_id is None
        else q.where(WalletKey.user_id == user_id)
    )
    return (await s.exec(q)).first()


async def ensure(s: AsyncSession, vault: WalletVault, kind: str, user_id: str | None = None) -> Pubkey:
    """The key's public address, creating and sealing a fresh key the first time."""
    if (kind in SYSTEM_KINDS) != (user_id is None):
        raise ValueError(f"{kind} keys are {'system' if kind in SYSTEM_KINDS else 'per user'}")
    row = await _row(s, kind, user_id)
    if row is None:
        sealed = vault.seal(kind, user_id, Keypair())
        row = WalletKey(
            kind=kind,
            user_id=user_id,
            pubkey=sealed.pubkey,
            enc_dek=sealed.enc_dek,
            enc_secret=sealed.enc_secret,
            nonce=sealed.nonce,
        )
        s.add(row)
        await s.flush()
    return Pubkey.from_string(row.pubkey)


async def pubkey(s: AsyncSession, kind: str, user_id: str | None = None) -> Pubkey | None:
    row = await _row(s, kind, user_id)
    return Pubkey.from_string(row.pubkey) if row else None


async def load(s: AsyncSession, vault: WalletVault, kind: str, user_id: str | None = None) -> Keypair:
    """Decrypt for signing. Callers keep the keypair only for the one transaction they sign."""
    row = await _row(s, kind, user_id)
    if row is None:
        raise LookupError(f"no {kind} key")
    return vault.open(kind, user_id, Sealed(row.pubkey, row.enc_dek, row.enc_secret, row.nonce))


async def destroy(s: AsyncSession, kind: str, user_id: str) -> None:
    """Delegate revoked: the agent key is destroyed (spec §2.3); a new link creates a new key."""
    row = await _row(s, kind, user_id)
    if row is not None:
        row.destroyed_at = clock.now()
        row.enc_secret, row.enc_dek = b"", b""
