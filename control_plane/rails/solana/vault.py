"""WalletVault (spec-solana §2.3): every key sealed with its own DEK (AES-256-GCM), the DEK sealed with the
master key. The AAD binds kind, user and public key, so one user's sealed key can never sign for another.
Secrets exist in memory only while signing and never appear in logs or reprs.
"""

from __future__ import annotations

import base64
import os
from dataclasses import dataclass
from pathlib import Path

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from solders.keypair import Keypair

NONCE = 12


class VaultError(Exception):
    """Wrong master key, tampered row or AAD mismatch: the key is not released (fail closed)."""


@dataclass(frozen=True)
class Sealed:
    pubkey: str
    enc_dek: bytes  # dek nonce ‖ AES-GCM(master, dek)
    enc_secret: bytes  # AES-GCM(dek, 64-byte keypair)
    nonce: bytes

    def __repr__(self) -> str:  # never print ciphertext either
        return f"Sealed(pubkey={self.pubkey})"


def aad(kind: str, user_id: str | None, pubkey: str) -> bytes:
    return f"tzx:wallet:v1|{kind}|{user_id or '-'}|{pubkey}".encode()


class WalletVault:
    def __init__(self, master_key: bytes) -> None:
        if len(master_key) != 32:
            raise VaultError("WALLET_MASTER_KEY must be 32 bytes (base64)")
        self._master = AESGCM(master_key)

    def __repr__(self) -> str:
        return "WalletVault(***)"

    def seal(self, kind: str, user_id: str | None, keypair: Keypair) -> Sealed:
        pub = str(keypair.pubkey())
        bound = aad(kind, user_id, pub)
        dek, dek_nonce, nonce = AESGCM.generate_key(256), os.urandom(NONCE), os.urandom(NONCE)
        enc_secret = AESGCM(dek).encrypt(nonce, bytes(keypair), bound)
        enc_dek = dek_nonce + self._master.encrypt(dek_nonce, dek, bound)
        return Sealed(pub, enc_dek, enc_secret, nonce)

    def open(self, kind: str, user_id: str | None, sealed: Sealed) -> Keypair:
        bound = aad(kind, user_id, sealed.pubkey)
        try:
            dek = self._master.decrypt(sealed.enc_dek[:NONCE], sealed.enc_dek[NONCE:], bound)
            secret = AESGCM(dek).decrypt(sealed.nonce, sealed.enc_secret, bound)
        except InvalidTag as exc:
            raise VaultError("sealed key does not open with this master key / binding") from exc
        keypair = Keypair.from_bytes(secret)
        if str(keypair.pubkey()) != sealed.pubkey:
            raise VaultError("sealed key does not match its public key")
        return keypair


def master_key(configured: str, keys_dir: str, *, demo: bool) -> bytes:
    """Configured key, or (demo only) a dev key generated once in the keys volume and never printed."""
    if configured:
        try:
            return base64.b64decode(configured, validate=True)
        except ValueError as exc:
            raise VaultError("WALLET_MASTER_KEY is not valid base64") from exc
    if not demo:
        raise VaultError("WALLET_MASTER_KEY is required outside demo mode")
    path = Path(keys_dir) / "wallet-master.key"
    if not path.exists():
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(base64.b64encode(os.urandom(32)))
    return base64.b64decode(path.read_bytes())
