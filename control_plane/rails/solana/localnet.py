"""In-process cluster for tests and the offline demo (ADR-0016): LiteSVM runs the real SPL Token, ATA and Memo
programs, so allowances, balances and failures behave exactly as on Devnet. Touched accounts and transaction
results are persisted to a JSON file in the keys volume so a restart keeps balances and open holds.
"""

from __future__ import annotations

import base64
import json
import struct
from pathlib import Path

from solders.account import Account
from solders.hash import Hash
from solders.keypair import Keypair
from solders.litesvm import LiteSVM
from solders.message import Message
from solders.pubkey import Pubkey
from solders.token.state import Mint, TokenAccount
from solders.transaction import Transaction

from control_plane.rails.solana import tx as txb
from control_plane.rails.solana.client import RpcRejected, SigStatus, TokenAccountInfo, TokenDelta, TxResult
from control_plane.rails.solana.programs import MEMO_PROGRAM, TOKEN_PROGRAM

_VALID_BLOCKS = 150
_TOKEN_ACCOUNT_LEN = 165


def _pack_mint(authority: Pubkey, supply: int = 0) -> bytes:
    return struct.pack("<I32sQBBI32s", 1, bytes(authority), supply, 6, 1, 0, bytes(32))


class LocalnetClient:
    cluster = "localnet"

    def __init__(self, state_file: str | Path | None = None) -> None:
        self._svm = LiteSVM()
        self._file = Path(state_file) if state_file else None
        self._txs: dict[str, TxResult] = {}
        self._height = 1
        self._load()

    # ── persistence ────────────────────────────────────────────────────────────────────────────────
    def _load(self) -> None:
        if not self._file or not self._file.exists():
            return
        state = json.loads(self._file.read_text())
        for key, acc in state["accounts"].items():
            self._svm.set_account(
                Pubkey.from_string(key),
                Account(
                    acc["lamports"], base64.b64decode(acc["data"]), Pubkey.from_string(acc["owner"]), False, 0
                ),
            )
        self._txs = {
            k: TxResult(
                k, v["slot"], v["err"], v["memos"], {a: TokenDelta(**d) for a, d in v["tokens"].items()}
            )
            for k, v in state["txs"].items()
        }
        self._height = int(state.get("height", 1))

    def _save(self, touched: list[Pubkey]) -> None:
        if not self._file:
            return
        state = json.loads(self._file.read_text()) if self._file.exists() else {"accounts": {}, "txs": {}}
        for key in touched:
            acc = self._svm.get_account(key)
            if acc is not None and not acc.executable:
                state["accounts"][str(key)] = {
                    "lamports": acc.lamports,
                    "data": base64.b64encode(bytes(acc.data)).decode(),
                    "owner": str(acc.owner),
                }
        state["txs"] = {
            k: {
                "slot": v.slot,
                "err": v.err,
                "memos": v.memos,
                "tokens": {a: d.__dict__ for a, d in v.tokens.items()},
            }
            for k, v in self._txs.items()
        }
        state["height"] = self._height
        self._file.parent.mkdir(parents=True, exist_ok=True)
        tmp = self._file.with_suffix(".tmp")
        tmp.write_text(json.dumps(state))
        tmp.replace(self._file)

    # ── local-only helpers (faucets; there is no Circle on localnet) ────────────────────────────────
    def ensure_mint(self, mint: str, authority: Pubkey) -> None:
        key = Pubkey.from_string(mint)
        if self._svm.get_account(key) is None:
            self._svm.set_account(key, Account(10**9, _pack_mint(authority), TOKEN_PROGRAM, False, 0))
            self._save([key])

    def airdrop(self, pubkey: Pubkey, lamports: int) -> None:
        self._svm.airdrop(pubkey, lamports)
        self._save([pubkey])

    async def faucet(self, mint: str, owner: Pubkey, amount: int, payer: Keypair, authority: Keypair) -> str:
        key = Pubkey.from_string(mint)
        dest = txb.ata(owner, key)
        built = txb.build(
            payer.pubkey(),
            [
                txb.create_ata_idempotent(payer.pubkey(), owner, key),
                txb.mint_to(key, dest, authority.pubkey(), amount),
            ],
            *(await self.latest_blockhash()),
            "tzx:v1:faucet",
        )
        built.tx.sign([payer, authority], built.tx.message.recent_blockhash)
        return await self.send(built.tx)

    def expire_blockhash(self) -> None:
        """E12 in tests: the old blockhash stops being valid."""
        self._svm.expire_blockhash()
        self._height += _VALID_BLOCKS + 1

    # ── SolanaClient protocol ──────────────────────────────────────────────────────────────────────
    async def genesis_hash(self) -> str:
        return "localnet"

    async def latest_blockhash(self) -> tuple[Hash, int]:
        return self._svm.latest_blockhash(), self._height + _VALID_BLOCKS

    async def block_height(self) -> int:
        return self._height

    def _token_snapshot(self, keys: list[Pubkey]) -> dict[str, tuple[str, str, int]]:
        out = {}
        for key in keys:
            acc = self._svm.get_account(key)
            if acc is not None and acc.owner == TOKEN_PROGRAM and len(acc.data) == _TOKEN_ACCOUNT_LEN:
                t = TokenAccount.from_bytes(bytes(acc.data))
                out[str(key)] = (str(t.mint), str(t.owner), t.amount)
        return out

    async def send(self, tx: Transaction) -> str:
        message: Message = tx.message
        keys = list(message.account_keys)
        before = self._token_snapshot(keys)
        result = self._svm.send_transaction(tx)
        if type(result).__name__ == "FailedTransactionMetadata":
            raise RpcRejected(str(result.err), None)  # preflight-equivalent: nothing landed
        self._height += 1
        after = self._token_snapshot(keys)
        tokens = {}
        for addr in sorted(set(before) | set(after)):
            mint, owner, _ = after.get(addr) or before[addr]
            tokens[addr] = TokenDelta(
                mint, owner, before.get(addr, (mint, owner, 0))[2], after.get(addr, (mint, owner, 0))[2]
            )
        memos = [
            bytes(ix.data).decode()
            for ix in message.instructions
            if keys[ix.program_id_index] == MEMO_PROGRAM
        ]
        signature = str(tx.signatures[0])
        self._txs[signature] = TxResult(signature, self._height, None, memos, tokens)
        self._save(keys)
        return signature

    async def status(self, signature: str) -> SigStatus | None:
        return SigStatus("finalized", self._txs[signature].err) if signature in self._txs else None

    async def transaction(self, signature: str) -> TxResult | None:
        return self._txs.get(signature)

    async def token_account(self, address: str) -> TokenAccountInfo | None:
        acc = self._svm.get_account(Pubkey.from_string(address))
        if acc is None or acc.owner != TOKEN_PROGRAM or len(acc.data) != _TOKEN_ACCOUNT_LEN:
            return None
        t = TokenAccount.from_bytes(bytes(acc.data))
        return TokenAccountInfo(
            address,
            str(t.mint),
            str(t.owner),
            t.amount,
            str(t.delegate) if t.delegate else None,
            t.delegated_amount,
        )

    async def mint_decimals(self, mint: str) -> int | None:
        acc = self._svm.get_account(Pubkey.from_string(mint))
        return Mint.from_bytes(bytes(acc.data)).decimals if acc is not None else None

    async def sol_balance(self, pubkey: str) -> int:
        return int(self._svm.get_balance(Pubkey.from_string(pubkey)) or 0)

    async def signatures_for(self, address: str, limit: int = 50) -> list[str]:
        hits = [s for s, r in self._txs.items() if address in r.tokens]
        return hits[-limit:][::-1]
