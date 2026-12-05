"""Google sign-in (ADR-0018): OpenID Connect authorization-code flow with PKCE, entirely server side.

The browser only carries an opaque `state`; the code is exchanged server-to-server over TLS, so the ID token
comes straight from Google's token endpoint and its claims are trusted after the checks OIDC Core §3.1.3.7
requires (issuer, audience, expiry, nonce) plus a verified email. Who may enter is decided here, by data:
the owner's email and GOOGLE_ALLOWED_EMAILS. There is no self-registration (ADR-0015 §8).
"""

from __future__ import annotations

import base64
import hashlib
import json
import secrets
import time
from dataclasses import dataclass
from urllib.parse import urlencode

import httpx

from control_plane.config import Settings
from control_plane.errors import AppError

GOOGLE_ISSUERS = frozenset({"accounts.google.com", "https://accounts.google.com"})
MOCK_ISSUER = "mock-google"
MOCK_CLIENT_ID = "trustzenix-demo"
FLOW_COOKIE = "tzx_oidc"
FLOW_TTL_S = 600
transport: httpx.AsyncBaseTransport | None = None  # tests route the token call to the simulated Google


@dataclass(frozen=True)
class Provider:
    auth_url: str
    token_url: str
    client_id: str
    client_secret: str
    issuers: frozenset[str]
    simulated: bool


@dataclass(frozen=True)
class Flow:
    """One sign-in attempt: the redirect URL and the secrets kept in the short-lived HttpOnly cookie."""

    url: str
    cookie: str


def provider(settings: Settings) -> Provider | None:
    """Real Google when a client id is configured; the simulated one only in demo mode; otherwise off."""
    if settings.google_client_id:
        return Provider(
            auth_url=settings.google_auth_url,
            token_url=settings.google_token_url,
            client_id=settings.google_client_id,
            client_secret=settings.google_client_secret.get_secret_value(),
            issuers=GOOGLE_ISSUERS,
            simulated=False,
        )
    if settings.demo_mode:
        return Provider(
            auth_url=settings.google_mock_public_url.rstrip("/") + "/mock/google/authorize",
            token_url=settings.mock_tbc_url.rstrip("/") + "/mock/google/token",
            client_id=MOCK_CLIENT_ID,
            client_secret="demo",  # noqa: S106 — the simulated Google accepts any secret
            issuers=frozenset({MOCK_ISSUER}),
            simulated=True,
        )
    return None


def redirect_uri(settings: Settings) -> str:
    return settings.public_base_url.rstrip("/") + "/api/auth/google/callback"


def _b64url(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode()


def start(settings: Settings, p: Provider) -> Flow:
    state, nonce, verifier = (secrets.token_urlsafe(32) for _ in range(3))
    query = {
        "response_type": "code",
        "client_id": p.client_id,
        "redirect_uri": redirect_uri(settings),
        "scope": "openid email profile",
        "state": state,
        "nonce": nonce,
        "code_challenge": _b64url(hashlib.sha256(verifier.encode()).digest()),
        "code_challenge_method": "S256",
        "prompt": "select_account",
    }
    return Flow(url=f"{p.auth_url}?{urlencode(query)}", cookie=f"{state}.{nonce}.{verifier}")


def read_flow(cookie: str | None, state: str) -> tuple[str, str]:
    """(nonce, verifier) when the returned state matches the one this browser started with."""
    parts = (cookie or "").split(".")
    if len(parts) != 3 or not state or not secrets.compare_digest(parts[0], state):
        raise AppError(400, "google_state", "sign-in expired; start again")
    return parts[1], parts[2]


async def exchange(settings: Settings, p: Provider, code: str, verifier: str) -> dict:
    """Code → ID token claims. No database transaction may be open while this runs."""
    form = {
        "grant_type": "authorization_code",
        "code": code,
        "redirect_uri": redirect_uri(settings),
        "client_id": p.client_id,
        "client_secret": p.client_secret,
        "code_verifier": verifier,
    }
    try:
        async with httpx.AsyncClient(timeout=settings.google_timeout_s, transport=transport) as client:
            res = await client.post(p.token_url, data=form, headers={"Accept": "application/json"})
    except httpx.HTTPError as exc:
        raise AppError(502, "google_unavailable", "Google did not answer") from exc
    if res.status_code != 200:
        raise AppError(401, "google_denied", "Google refused the sign-in")
    try:
        token = res.json()["id_token"]
        return json.loads(base64.urlsafe_b64decode(token.split(".")[1] + "=="))
    except (KeyError, IndexError, ValueError) as exc:
        raise AppError(502, "google_bad_token", "unexpected answer from Google") from exc


def verified_email(claims: dict, p: Provider, nonce: str) -> str:
    """The email, after every check passes; anything missing or wrong is a refusal (fail closed)."""
    aud = claims.get("aud")
    audiences = aud if isinstance(aud, list) else [aud]
    checks = (
        claims.get("iss") in p.issuers,
        p.client_id in audiences,
        isinstance(claims.get("exp"), int | float) and claims["exp"] > time.time(),
        isinstance(claims.get("nonce"), str) and secrets.compare_digest(claims["nonce"], nonce),
        claims.get("email_verified") is True,
        isinstance(claims.get("email"), str) and "@" in claims["email"],
    )
    if not all(checks):
        raise AppError(401, "google_denied", "the Google answer did not pass the checks")
    return str(claims["email"]).strip().casefold()


def allowed(settings: Settings, email: str) -> bool:
    """Anyone may sign up with Google (ADR-0021 §4); GOOGLE_ALLOWED_EMAILS, if set, keeps a pilot closed."""
    wanted = {e.strip().casefold() for e in settings.google_allowed_emails if e.strip()}
    return not wanted or email in wanted
