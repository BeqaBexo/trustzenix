"""TOTP second factor (RFC 6238 via pyotp) and recovery codes (ADR-0015)."""

from __future__ import annotations

import hmac
import secrets

import pyotp
import segno

from control_plane import clock

ISSUER = "TrustZenix"
RECOVERY_CODES = 10
_ALPHABET = "23456789abcdefghjkmnpqrstuvwxyz"  # no 0/o, 1/l/i


def new_secret() -> str:
    return pyotp.random_base32()


def provisioning_uri(secret: str, email: str) -> str:
    return pyotp.TOTP(secret).provisioning_uri(name=email, issuer_name=ISSUER)


def qr_data_uri(uri: str) -> str:
    """Server-rendered SVG data URI: no third-party script or service ever sees the secret."""
    return segno.make(uri, error="m").svg_data_uri(scale=5, border=2, dark="#161618", light="#ffffff")


def match_step(secret: str, code: str, last_step: int | None) -> int | None:
    """The accepted time-step (±1 for clock drift), or None. A step at or before `last_step` is a replay."""
    code = code.strip().replace(" ", "")
    if not (code.isdigit() and len(code) == 6):
        return None
    totp = pyotp.TOTP(secret)
    current = totp.timecode(clock.now())
    for step in (current - 1, current, current + 1):
        if (last_step is None or step > last_step) and hmac.compare_digest(totp.generate_otp(step), code):
            return step
    return None


def new_recovery_codes() -> list[str]:
    return [
        "-".join("".join(secrets.choice(_ALPHABET) for _ in range(5)) for _ in range(2))
        for _ in range(RECOVERY_CODES)
    ]


def normalise_recovery(code: str) -> str:
    return code.strip().lower().replace(" ", "")
