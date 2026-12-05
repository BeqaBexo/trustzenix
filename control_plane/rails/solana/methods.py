"""Solana payment methods (spec-solana §2.2, §3.4, §3.5).

- Managed wallet: a key created and sealed by us, bound to the user; the agent signs with it.
- Own wallet (delegate): ownership proven with a signed SIWS-style message (single-use 5-minute nonce),
  then an `ApproveChecked` we build, the wallet signs, and we co-sign **only** if the message bytes hash to
  exactly what we issued. The allowance (= mandate `budget_usdc`) is enforced by the token program.

Rules: no DB transaction is open while the cluster is called; every change is in the audit chain.
"""

from __future__ import annotations

import base64
import hashlib
import secrets
from datetime import timedelta

from solders.pubkey import Pubkey
from solders.signature import Signature
from solders.transaction import Transaction
from sqlmodel import col, select
from sqlmodel.ext.asyncio.session import AsyncSession

from control_plane import clock, db
from control_plane.audit import chain
from control_plane.errors import AppError
from control_plane.ids import new_id
from control_plane.models import PaymentMethod, User, WalletChallenge
from control_plane.rails.solana import keys, ledger, verify
from control_plane.rails.solana import tx as txb
from control_plane.rails.solana.amounts import fmt_usdc, to_base_units
from control_plane.rails.solana.localnet import LocalnetClient
from control_plane.rails.solana.runtime import SolanaRail

CHALLENGE_TTL = timedelta(minutes=5)


def short(address: str) -> str:
    return f"{address[:4]}…{address[-4:]}"


def _pubkey(address: str) -> Pubkey:
    try:
        return Pubkey.from_string(address)
    except ValueError as exc:
        raise AppError(422, "wallet_address_invalid", "not a Solana address") from exc


async def active(s: AsyncSession, user_id: str) -> PaymentMethod | None:
    return (
        await s.exec(
            select(PaymentMethod).where(
                PaymentMethod.user_id == user_id,
                PaymentMethod.rail == "solana",
                PaymentMethod.status == "active",
            )
        )
    ).first()


async def listing(s: AsyncSession, user_id: str) -> list[PaymentMethod]:
    return list(
        (
            await s.exec(
                select(PaymentMethod)
                .where(PaymentMethod.user_id == user_id, col(PaymentMethod.status) != "pending")
                .order_by(col(PaymentMethod.created_at).desc())
            )
        ).all()
    )


async def _no_active(s: AsyncSession, user_id: str) -> None:
    if await active(s, user_id):
        raise AppError(409, "method_exists", "remove the linked Solana method first")


# ── managed wallet ─────────────────────────────────────────────────────────────────────────────────────
async def link_managed(rail: SolanaRail, user_id: str) -> PaymentMethod:
    async with db.session_scope() as s:
        await _no_active(s, user_id)
        owner = await keys.ensure(s, rail.vault, "managed", user_id)
        method = PaymentMethod(
            id=new_id("pm"),
            user_id=user_id,
            rail="solana",
            mode="managed",
            display=short(str(owner)),
            sol_owner=str(owner),
            sol_ata=str(txb.ata(owner, rail.mint)),
            status="active",
        )
        s.add(method)
        await chain.append(
            s,
            "human",
            "payment_method.linked",
            {"method": method.id, "mode": "managed", "address": method.display},
        )
    if isinstance(rail.client, LocalnetClient):  # there is no Circle faucet on localnet: top up test USDC
        await local_faucet(rail, owner, to_base_units(rail.settings.solana_localnet_faucet_usdc))
    return method


async def local_faucet(rail: SolanaRail, owner: Pubkey, amount: int) -> str:
    assert isinstance(rail.client, LocalnetClient)
    async with db.session_scope() as s:
        payer = await keys.load(s, rail.vault, "fee_payer")
        authority = await keys.load(s, rail.vault, "faucet")
    signature = await rail.client.faucet(str(rail.mint), owner, amount, payer, authority)
    async with db.session_scope() as s:
        await chain.append(
            s,
            "system",
            "solana.faucet",
            {"to": short(str(owner)), "usdc": fmt_usdc(amount), "signature": signature},
        )
    return signature


# ── own wallet: ownership proof ────────────────────────────────────────────────────────────────────────
def _siws_text(
    domain: str, uri: str, address: str, user_id: str, nonce: str, issued: str, expires: str
) -> str:
    return (
        f"{domain} wants you to sign in with your Solana account:\n{address}\n\n"
        "Link this wallet to TrustZenix. Signing moves no funds.\n\n"
        f"URI: {uri}\nVersion: 1\nChain ID: devnet\nUser: {user_id}\nNonce: {nonce}\n"
        f"Issued At: {issued}\nExpiration Time: {expires}"
    )


async def challenge(rail: SolanaRail, user_id: str, address: str) -> dict:
    _pubkey(address)
    now = clock.now()
    uri = rail.settings.public_base_url
    text = _siws_text(
        uri.split("//")[-1].split("/")[0],
        uri,
        address,
        user_id,
        secrets.token_hex(16),
        now.isoformat(timespec="seconds"),
        (now + CHALLENGE_TTL).isoformat(timespec="seconds"),
    )
    async with db.session_scope() as s:
        row = WalletChallenge(
            id=new_id("wch"),
            user_id=user_id,
            purpose="siws",
            address=address,
            value=text,
            expires_at=now + CHALLENGE_TTL,
        )
        s.add(row)
        return {"challenge_id": row.id, "message": text}


async def _take(s: AsyncSession, user_id: str, challenge_id: str, purpose: str) -> WalletChallenge:
    row = await s.get(WalletChallenge, challenge_id, with_for_update=True)
    if (
        row is None
        or row.user_id != user_id
        or row.purpose != purpose
        or row.used_at is not None
        or clock.now() > row.expires_at
    ):
        raise AppError(
            400, "wallet_challenge_invalid", "this request is invalid, used or expired: start again"
        )
    row.used_at = clock.now()
    return row


async def prove_ownership(
    rail: SolanaRail, user_id: str, challenge_id: str, signature_b64: str
) -> PaymentMethod:
    async with db.session_scope() as s:
        row = await _take(s, user_id, challenge_id, "siws")
        try:
            sig = Signature.from_bytes(base64.b64decode(signature_b64, validate=True))
            ok = sig.verify(_pubkey(row.address), row.value.encode())
        except ValueError:
            ok = False
        if not ok:
            await chain.append(s, "firewall", "wallet.ownership_failed", {"address": short(row.address)})
            await s.commit()
            raise AppError(401, "wallet_signature_invalid", "the wallet signature does not match")
        await _no_active(s, user_id)
        agent = await keys.ensure(s, rail.vault, "agent", user_id)
        owner = Pubkey.from_string(row.address)
        method = PaymentMethod(
            id=new_id("pm"),
            user_id=user_id,
            rail="solana",
            mode="delegate",
            display=short(row.address),
            sol_owner=row.address,
            sol_ata=str(txb.ata(owner, rail.mint)),
            agent_pubkey=str(agent),
            status="pending",
        )
        s.add(method)
        await chain.append(
            s, "human", "wallet.ownership_proven", {"method": method.id, "address": method.display}
        )
        return method


# ── own wallet: approve / revoke (server builds, wallet signs, server co-signs exact bytes) ────────────
async def _pending(s: AsyncSession, user_id: str, method_id: str, statuses: tuple[str, ...]) -> PaymentMethod:
    m = await s.get(PaymentMethod, method_id)
    if m is None or m.user_id != user_id or m.mode != "delegate" or m.status not in statuses:
        raise AppError(404, "method_not_found", "payment method not found")
    return m


async def build_delegate_tx(
    rail: SolanaRail, user_id: str, method_id: str, purpose: str, budget_base: int
) -> dict:
    """purpose = approve (allowance = budget) | revoke. Returns the unsigned transaction for the wallet."""
    async with db.session_scope() as s:
        m = await _pending(
            s, user_id, method_id, ("pending", "active") if purpose == "approve" else ("active",)
        )
        fee_payer = await keys.ensure(s, rail.vault, "fee_payer")
        owner, agent = Pubkey.from_string(m.sol_owner), Pubkey.from_string(m.agent_pubkey or "")
    blockhash, last_valid = await rail.client.latest_blockhash()
    if purpose == "approve":
        ixs = [
            txb.create_ata_idempotent(fee_payer, owner, rail.mint),
            txb.approve_checked(txb.ata(owner, rail.mint), rail.mint, agent, owner, budget_base),
        ]
    else:
        ixs = [txb.revoke(txb.ata(owner, rail.mint), owner)]
    built = txb.build(fee_payer, ixs, blockhash, last_valid, f"tzx:v1:{purpose}:{method_id}")
    async with db.session_scope() as s:
        row = WalletChallenge(
            id=new_id("wch"),
            user_id=user_id,
            purpose=purpose,
            address=m.sol_owner,
            value=built.message_sha256,
            method_id=method_id,
            expires_at=clock.now() + CHALLENGE_TTL,
        )
        s.add(row)
        await chain.append(
            s, "human", f"wallet.{purpose}_built", {"method": method_id, "usdc": fmt_usdc(budget_base)}
        )
    return {
        "challenge_id": row.id,
        "transaction": base64.b64encode(bytes(built.tx)).decode(),
        "message_sha256": built.message_sha256,
        "budget_usdc": fmt_usdc(budget_base),
    }


def cosign_check(signed: Transaction, expected_sha256: str, fee_payer: Pubkey, owner: Pubkey) -> None:
    """Fee-payer protection (spec §3.5 step 5): only the exact message we built,
    signed by the owner.

    Any extra instruction, other delegate, amount, fee payer or blockhash changes the message bytes.
    """
    message = signed.message
    if hashlib.sha256(bytes(message)).hexdigest() != expected_sha256:
        raise AppError(422, "cosign_mismatch", "the signed transaction differs from the one we built")
    keys_ = list(message.account_keys)
    if not keys_ or keys_[0] != fee_payer or owner not in keys_:
        raise AppError(422, "cosign_mismatch", "unexpected fee payer or signer")
    results = signed.verify_with_results()
    if not results[keys_.index(owner)]:
        raise AppError(422, "cosign_unsigned", "the wallet did not sign the transaction")


async def submit_delegate_tx(
    rail: SolanaRail, user_id: str, method_id: str, challenge_id: str, signed_b64: str, budget_base: int
) -> PaymentMethod:
    async with db.session_scope() as s:
        ch = await _take(s, user_id, challenge_id, "approve")
        purpose = ch.purpose
        if ch.method_id != method_id:
            raise AppError(400, "wallet_challenge_invalid", "challenge belongs to another method")
        m = await _pending(s, user_id, method_id, ("pending", "active"))
        fee_payer_kp = await keys.load(s, rail.vault, "fee_payer")
        expected, owner_s, ata_s, agent_s = ch.value, m.sol_owner, m.sol_ata, m.agent_pubkey
    return await _cosign_send(
        rail,
        user_id,
        method_id,
        signed_b64,
        expected,
        fee_payer_kp,
        owner_s,
        ata_s,
        agent_s,
        purpose,
        budget_base,
    )


async def submit_revoke_tx(
    rail: SolanaRail, user_id: str, method_id: str, challenge_id: str, signed_b64: str
) -> PaymentMethod:
    async with db.session_scope() as s:
        ch = await _take(s, user_id, challenge_id, "revoke")
        if ch.method_id != method_id:
            raise AppError(400, "wallet_challenge_invalid", "challenge belongs to another method")
        m = await _pending(s, user_id, method_id, ("active",))
        fee_payer_kp = await keys.load(s, rail.vault, "fee_payer")
        expected, owner_s, ata_s, agent_s = ch.value, m.sol_owner, m.sol_ata, m.agent_pubkey
    return await _cosign_send(
        rail, user_id, method_id, signed_b64, expected, fee_payer_kp, owner_s, ata_s, agent_s, "revoke", 0
    )


async def _cosign_send(
    rail: SolanaRail,
    user_id: str,
    method_id: str,
    signed_b64: str,
    expected: str,
    fee_payer_kp,
    owner_s: str,
    ata_s: str,
    agent_s: str | None,
    purpose: str,
    budget_base: int,
) -> PaymentMethod:
    try:
        signed = Transaction.from_bytes(base64.b64decode(signed_b64, validate=True))
    except ValueError as exc:
        raise AppError(422, "cosign_mismatch", "not a Solana transaction") from exc
    cosign_check(signed, expected, fee_payer_kp.pubkey(), Pubkey.from_string(owner_s))
    signed.partial_sign([fee_payer_kp], signed.message.recent_blockhash)
    memo_text = f"tzx:v1:{purpose}:{method_id}"

    def make(_blockhash, _last_valid):
        return txb.Built(signed, memo_text, str(signed.message.recent_blockhash), 0), []

    outcome = await ledger.run(
        rail.client,
        method_id,
        purpose,
        make,
        verify.Expect(str(rail.mint), memo_text, {}),
        amount=budget_base,
    )
    if outcome.status != "confirmed":
        raise AppError(502, "solana_tx_failed", outcome.error or "the transaction did not confirm")
    info = await rail.client.token_account(ata_s)  # the allowance as the chain sees it, not as we think it is
    async with db.session_scope() as s:
        m = await s.get(PaymentMethod, method_id)
        assert m is not None
        if purpose == "approve":
            if info is None or info.delegate != agent_s or info.delegated_amount != budget_base:
                raise AppError(502, "delegate_not_set", "the allowance is not visible on-chain")
            m.status, m.delegated_base, m.approve_signature = "active", budget_base, outcome.signature
        else:
            m.status, m.delegated_base = "revoked", 0
            await keys.destroy(s, "agent", user_id)
        m.updated_at = clock.now()
        await chain.append(
            s,
            "human",
            "payment_method.linked" if purpose == "approve" else "payment_method.removed",
            {
                "method": method_id,
                "mode": "delegate",
                "usdc": fmt_usdc(budget_base),
                "signature": outcome.signature,
            },
        )
        return m


async def remove_managed(user_id: str, method_id: str) -> None:
    async with db.session_scope() as s:
        m = await s.get(PaymentMethod, method_id)
        if m is None or m.user_id != user_id or m.mode != "managed" or m.status != "active":
            raise AppError(404, "method_not_found", "payment method not found")
        m.status, m.updated_at = (
            "revoked",
            clock.now(),
        )  # the key stays sealed: its test funds are not destroyed
        await chain.append(s, "human", "payment_method.removed", {"method": method_id, "mode": "managed"})


async def set_preferred(user_id: str, rail_name: str) -> None:
    if rail_name not in ("tbc", "solana"):
        raise AppError(422, "rail_unknown", "unknown rail")
    async with db.session_scope() as s:
        user = await s.get(User, user_id)
        assert user is not None
        user.preferred_rail = rail_name
        await chain.append(s, "human", "payment_method.preferred", {"rail": rail_name})
