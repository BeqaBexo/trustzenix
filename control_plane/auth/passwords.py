"""Passwords (ADR-0015, NIST SP 800-63B): Argon2id, 12–128 chars, no composition rules, common list blocked.

Hashing is CPU-bound, so it runs in a worker thread and never blocks the event loop.
"""

from __future__ import annotations

import asyncio
import contextlib
from functools import cache
from pathlib import Path

from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError, VerifyMismatchError

MIN_LENGTH, MAX_LENGTH = 12, 128
_HASHER = PasswordHasher()  # argon2-cffi defaults = RFC 9106 low-memory profile (t=3, m=64 MiB, p=4)


@cache
def _common() -> frozenset[str]:
    text = Path(__file__).with_name("common_passwords.txt").read_text(encoding="utf-8")
    return frozenset(line.strip() for line in text.splitlines() if line.strip())


@cache
def _dummy_hash() -> str:
    return _HASHER.hash("timing equaliser, never a real password")


def policy_error(password: str, email: str = "") -> str | None:
    """A stable error code, or None when the password is acceptable."""
    if len(password) < MIN_LENGTH:
        return "password_too_short"
    if len(password) > MAX_LENGTH:
        return "password_too_long"
    lowered = password.lower()
    local = email.split("@", 1)[0].lower()
    if lowered in _common() or lowered.strip("0123456789!") in _common():
        return "password_common"
    if (local and len(local) >= 4 and local in lowered) or "trustzenix" in lowered:
        return "password_context"
    return None


async def hash_password(password: str) -> str:
    return await asyncio.to_thread(_HASHER.hash, password)


def _verify(stored: str | None, password: str) -> tuple[bool, str | None]:
    if stored is None:
        with contextlib.suppress(VerificationError):  # same work for unknown users: no timing oracle
            _HASHER.verify(_dummy_hash(), password)
        return False, None
    try:
        _HASHER.verify(stored, password)
    except (VerifyMismatchError, VerificationError, InvalidHashError):
        return False, None
    return True, _HASHER.hash(password) if _HASHER.check_needs_rehash(stored) else None


async def verify_password(stored: str | None, password: str) -> tuple[bool, str | None]:
    """(matches, new hash if the parameters changed)."""
    return await asyncio.to_thread(_verify, stored, password[:MAX_LENGTH])


async def hash_secret(value: str) -> str:
    """Recovery codes use the same Argon2id hashing."""
    return await hash_password(value)


async def verify_secret(stored: str, value: str) -> bool:
    return (await verify_password(stored, value))[0]
