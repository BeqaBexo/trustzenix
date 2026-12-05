"""Transaction builders (spec-solana §4.1, §3.5). They build only — never sign with a key or send.

The five instructions are packed by hand (ADR-0016) so the co-sign check can compare exact bytes:
ATA CreateIdempotent, SPL TransferChecked (12), ApproveChecked (13), Revoke (5) and Memo.
"""

from __future__ import annotations

import hashlib
import struct
from dataclasses import dataclass

from solders.hash import Hash
from solders.instruction import AccountMeta, Instruction
from solders.message import Message
from solders.pubkey import Pubkey
from solders.token.associated import get_associated_token_address
from solders.transaction import Transaction

from control_plane.rails.solana.amounts import DECIMALS
from control_plane.rails.solana.programs import (
    ATA_PROGRAM,
    MEMO_PREFIX,
    MEMO_PROGRAM,
    SYSTEM_PROGRAM,
    TOKEN_PROGRAM,
)

_U64_MAX = 2**64 - 1


def ata(owner: Pubkey, mint: Pubkey) -> Pubkey:
    return get_associated_token_address(owner, mint)


def _u64(amount: int) -> int:
    if not 0 <= amount <= _U64_MAX:
        raise ValueError("amount out of u64 range")
    return amount


def create_ata_idempotent(payer: Pubkey, owner: Pubkey, mint: Pubkey) -> Instruction:
    return Instruction(
        ATA_PROGRAM,
        bytes([1]),
        [
            AccountMeta(payer, is_signer=True, is_writable=True),
            AccountMeta(ata(owner, mint), is_signer=False, is_writable=True),
            AccountMeta(owner, is_signer=False, is_writable=False),
            AccountMeta(mint, is_signer=False, is_writable=False),
            AccountMeta(SYSTEM_PROGRAM, is_signer=False, is_writable=False),
            AccountMeta(TOKEN_PROGRAM, is_signer=False, is_writable=False),
        ],
    )


def transfer_checked(
    source: Pubkey, mint: Pubkey, dest: Pubkey, authority: Pubkey, amount: int
) -> Instruction:
    return Instruction(
        TOKEN_PROGRAM,
        bytes([12]) + struct.pack("<QB", _u64(amount), DECIMALS),
        [
            AccountMeta(source, is_signer=False, is_writable=True),
            AccountMeta(mint, is_signer=False, is_writable=False),
            AccountMeta(dest, is_signer=False, is_writable=True),
            AccountMeta(authority, is_signer=True, is_writable=False),
        ],
    )


def approve_checked(
    source: Pubkey, mint: Pubkey, delegate: Pubkey, owner: Pubkey, amount: int
) -> Instruction:
    return Instruction(
        TOKEN_PROGRAM,
        bytes([13]) + struct.pack("<QB", _u64(amount), DECIMALS),
        [
            AccountMeta(source, is_signer=False, is_writable=True),
            AccountMeta(mint, is_signer=False, is_writable=False),
            AccountMeta(delegate, is_signer=False, is_writable=False),
            AccountMeta(owner, is_signer=True, is_writable=False),
        ],
    )


def revoke(source: Pubkey, owner: Pubkey) -> Instruction:
    return Instruction(
        TOKEN_PROGRAM,
        bytes([5]),
        [
            AccountMeta(source, is_signer=False, is_writable=True),
            AccountMeta(owner, is_signer=True, is_writable=False),
        ],
    )


def mint_to(mint: Pubkey, dest: Pubkey, authority: Pubkey, amount: int) -> Instruction:
    """Localnet faucet only (the devnet mint authority is Circle's)."""
    return Instruction(
        TOKEN_PROGRAM,
        bytes([7]) + struct.pack("<Q", _u64(amount)),
        [
            AccountMeta(mint, is_signer=False, is_writable=True),
            AccountMeta(dest, is_signer=False, is_writable=True),
            AccountMeta(authority, is_signer=True, is_writable=False),
        ],
    )


def memo(text: str) -> Instruction:
    if not text.startswith(MEMO_PREFIX) or len(text.encode()) > 200:
        raise ValueError("memo must start with tzx:v1: and stay under 200 bytes")
    return Instruction(MEMO_PROGRAM, text.encode(), [])


@dataclass(frozen=True)
class Built:
    """An unsigned transaction and what we expect it to do (kept until it is verified on-chain)."""

    tx: Transaction
    memo: str
    blockhash: str
    last_valid_block_height: int

    @property
    def message_bytes(self) -> bytes:
        return bytes(self.tx.message)

    @property
    def message_sha256(self) -> str:
        return hashlib.sha256(self.message_bytes).hexdigest()


def build(
    fee_payer: Pubkey, instructions: list[Instruction], blockhash: Hash, last_valid: int, memo_text: str
) -> Built:
    message = Message.new_with_blockhash([*instructions, memo(memo_text)], fee_payer, blockhash)
    return Built(Transaction.new_unsigned(message), memo_text, str(blockhash), last_valid)


def hold_instructions(
    fee_payer: Pubkey, source_owner: Pubkey, authority: Pubkey, escrow: Pubkey, mint: Pubkey, amount: int
) -> list[Instruction]:
    """User ATA → escrow ATA; `authority` is the agent (delegate mode) or the managed wallet itself."""
    return [
        create_ata_idempotent(fee_payer, escrow, mint),
        transfer_checked(ata(source_owner, mint), mint, ata(escrow, mint), authority, amount),
    ]


def settle_instructions(
    fee_payer: Pubkey,
    escrow: Pubkey,
    merchant: Pubkey,
    buyer: Pubkey,
    mint: Pubkey,
    delivered: int,
    refund: int,
) -> list[Instruction]:
    """One atomic transaction: escrow → merchant (delivered), escrow → buyer (remainder, omitted if zero)."""
    out: list[Instruction] = []
    if delivered:
        out += [
            create_ata_idempotent(fee_payer, merchant, mint),
            transfer_checked(ata(escrow, mint), mint, ata(merchant, mint), escrow, delivered),
        ]
    if refund:
        out.append(transfer_checked(ata(escrow, mint), mint, ata(buyer, mint), escrow, refund))
    return out
