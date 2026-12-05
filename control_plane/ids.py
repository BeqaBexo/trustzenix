"""Short prefixed, unguessable identifiers (mnd_…, run_…, cart_…)."""

from __future__ import annotations

import secrets

_ALPHABET = "0123456789ABCDEFGHJKMNPQRSTVWXYZ"  # Crockford base32: no I/L/O/U


def new_id(prefix: str, length: int = 10) -> str:
    return f"{prefix}_" + "".join(secrets.choice(_ALPHABET) for _ in range(length))
