"""Ed25519 signing over canonical JSON (spec §6, §6.4). Keys live in KEYS_DIR (git-ignored)."""

from __future__ import annotations

import base64
from pathlib import Path
from typing import Any

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey, Ed25519PublicKey
from cryptography.hazmat.primitives.serialization import Encoding, NoEncryption, PrivateFormat, PublicFormat

from control_plane.canonical import canonical_json


def b64(data: bytes) -> str:
    return base64.b64encode(data).decode("ascii")


def unb64(text: str) -> bytes:
    return base64.b64decode(text.encode("ascii"), validate=True)


def public_key_b64(private_key: Ed25519PrivateKey) -> str:
    return b64(private_key.public_key().public_bytes(Encoding.Raw, PublicFormat.Raw))


def sign_payload(private_key: Ed25519PrivateKey, payload: Any) -> str:
    """Sign canonical JSON of `payload` (or the raw string if one is given)."""
    message = payload if isinstance(payload, str) else canonical_json(payload)
    return b64(private_key.sign(message.encode("utf-8")))


def verify_payload(public_key_b64_value: str, payload: Any, signature_b64: str) -> bool:
    """Never raises: any malformed key/signature is simply invalid (fail closed)."""
    message = payload if isinstance(payload, str) else canonical_json(payload)
    try:
        key = Ed25519PublicKey.from_public_bytes(unb64(public_key_b64_value))
        key.verify(unb64(signature_b64), message.encode("utf-8"))
    except (InvalidSignature, ValueError, TypeError):
        return False
    return True


class KeyStore:
    """File-backed Ed25519 keys: <dir>/<key_id>.key holds the raw 32-byte seed, base64."""

    def __init__(self, directory: str | Path) -> None:
        self.directory = Path(directory)

    def _path(self, key_id: str) -> Path:
        if not key_id.replace("-", "").replace("_", "").isalnum():
            raise ValueError(f"invalid key id: {key_id!r}")
        return self.directory / f"{key_id}.key"

    def exists(self, key_id: str) -> bool:
        return self._path(key_id).exists()

    def generate(self, key_id: str, *, overwrite: bool = False) -> Ed25519PrivateKey:
        path = self._path(key_id)
        if path.exists() and not overwrite:
            return self.load(key_id)
        self.directory.mkdir(parents=True, exist_ok=True)
        key = Ed25519PrivateKey.generate()
        seed = key.private_bytes(Encoding.Raw, PrivateFormat.Raw, NoEncryption())
        path.write_text(b64(seed), encoding="ascii")
        path.chmod(0o600)
        return key

    def load(self, key_id: str) -> Ed25519PrivateKey:
        seed = unb64(self._path(key_id).read_text(encoding="ascii").strip())
        return Ed25519PrivateKey.from_private_bytes(seed)

    def public_b64(self, key_id: str) -> str:
        return public_key_b64(self.load(key_id))
