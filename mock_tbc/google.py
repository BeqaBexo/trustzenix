"""Simulated Google sign-in for the demo (ADR-0018): the same OIDC authorization-code + PKCE contract as
accounts.google.com, so TrustZenix runs one code path with or without real Google credentials.

An "account chooser" page asks for an email (no password: it is a stand-in, not an identity provider);
the token endpoint checks the code, redirect URI and PKCE verifier and returns an unsigned ID token.
In-memory by design.
"""

from __future__ import annotations

import base64
import hashlib
import html
import json
import os
import secrets
import time
from dataclasses import dataclass
from urllib.parse import urlencode

from fastapi import APIRouter, Form
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse

router = APIRouter(prefix="/mock/google", tags=["mock google"])
ISSUER = "mock-google"
CODE_TTL_S = 120


@dataclass
class _Grant:
    client_id: str
    redirect_uri: str
    nonce: str
    challenge: str
    email: str
    name: str
    expires: float


_grants: dict[str, _Grant] = {}


def _b64url(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode()


_CSS = (
    "*{box-sizing:border-box} body{margin:0;min-height:100vh;display:grid;place-items:center;"
    "background:#f0f4f9;font-family:'Google Sans',Roboto,system-ui,sans-serif;color:#1f1f1f}"
    ".c{width:min(440px,92vw);background:#fff;border-radius:28px;padding:36px 36px 28px;"
    "box-shadow:0 1px 3px #0002} .g{font-size:22px;font-weight:500;letter-spacing:-.3px}"
    ".g b:nth-child(1),.g b:nth-child(4){color:#4285f4} .g b:nth-child(2),.g b:nth-child(6){color:#ea4335}"
    ".g b:nth-child(3){color:#fbbc05} .g b:nth-child(5){color:#34a853}"
    "h1{font-size:24px;font-weight:400;margin:18px 0 6px} p{margin:0 0 22px;color:#444;font-size:14px}"
    ".t{display:inline-block;margin-bottom:18px;border-radius:99px;background:#fef7e0;color:#7a5a00;"
    "font-size:12px;padding:4px 10px} label{font-size:12px;color:#444}"
    "input{width:100%;margin:6px 0 20px;padding:14px;border:1px solid #747775;border-radius:8px;"
    "font-size:16px}"
    "input:focus{outline:2px solid #0b57d0;border-color:transparent}"
    ".r{display:flex;justify-content:space-between;align-items:center}"
    "a{color:#0b57d0;text-decoration:none;font-size:14px;font-weight:500}"
    "button{border:0;border-radius:99px;background:#0b57d0;color:#fff;font-size:14px;font-weight:500;"
    "padding:10px 24px;cursor:pointer}"
)
_PAGE = (
    '<!doctype html><html lang="ka"><meta charset="utf-8">'
    '<meta name="viewport" content="width=device-width,initial-scale=1"><title>Google · სატესტო</title>'
    '<style>{css}</style><div class="c"><div class="g"><b>G</b><b>o</b><b>o</b><b>g</b><b>l</b><b>e</b></div>'
    "<h1>ანგარიშის არჩევა</h1><p>გასაგრძელებლად: <b>TrustZenix</b></p>"
    '<span class="t">სატესტო Google · დემო</span><form method="post" action="/mock/google/authorize">{hidden}'
    '<label for="e">ელფოსტა</label>'
    '<input id="e" name="email" type="email" required value="{email}" autofocus>'
    '<div class="r"><a href="{cancel}">გაუქმება</a><button type="submit">გაგრძელება</button></div>'
    "</form></div></html>"
)


@router.get("/authorize", response_class=HTMLResponse, response_model=None)
async def authorize_page(
    client_id: str = "",
    redirect_uri: str = "",
    state: str = "",
    nonce: str = "",
    code_challenge: str = "",
    code_challenge_method: str = "",
    response_type: str = "",
) -> HTMLResponse | JSONResponse:
    if response_type != "code" or code_challenge_method != "S256" or not redirect_uri.startswith("http"):
        return JSONResponse({"error": "invalid_request"}, status_code=400)
    fields = {
        "client_id": client_id,
        "redirect_uri": redirect_uri,
        "state": state,
        "nonce": nonce,
        "code_challenge": code_challenge,
    }
    hidden = "".join(f'<input type="hidden" name="{k}" value="{html.escape(v)}">' for k, v in fields.items())
    cancel = html.escape(f"{redirect_uri}?{urlencode({'error': 'access_denied', 'state': state})}")
    email = html.escape(os.environ.get("MOCK_GOOGLE_EMAIL", "nino@sadarbazo.example"))
    return HTMLResponse(_PAGE.format(css=_CSS, hidden=hidden, cancel=cancel, email=email))


@router.post("/authorize")
async def authorize(
    email: str = Form(...),
    client_id: str = Form(...),
    redirect_uri: str = Form(...),
    state: str = Form(...),
    nonce: str = Form(...),
    code_challenge: str = Form(...),
) -> RedirectResponse:
    code = secrets.token_urlsafe(24)
    name = email.split("@")[0].replace(".", " ").title()
    _grants[code] = _Grant(
        client_id, redirect_uri, nonce, code_challenge, email.strip(), name, time.time() + CODE_TTL_S
    )
    return RedirectResponse(f"{redirect_uri}?{urlencode({'code': code, 'state': state})}", status_code=303)


@router.post("/token", response_model=None)
async def token(
    grant_type: str = Form(...),
    code: str = Form(...),
    redirect_uri: str = Form(...),
    client_id: str = Form(...),
    code_verifier: str = Form(...),
    client_secret: str = Form(""),
) -> dict | JSONResponse:
    grant = _grants.pop(code, None)  # a code works once
    challenge = _b64url(hashlib.sha256(code_verifier.encode()).digest())
    if (
        grant_type != "authorization_code"
        or grant is None
        or grant.expires < time.time()
        or grant.client_id != client_id
        or grant.redirect_uri != redirect_uri
        or not secrets.compare_digest(grant.challenge, challenge)
    ):
        return JSONResponse({"error": "invalid_grant"}, status_code=400)
    now = int(time.time())
    claims = {
        "iss": ISSUER,
        "aud": client_id,
        "sub": hashlib.sha256(grant.email.casefold().encode()).hexdigest()[:21],
        "email": grant.email,
        "email_verified": True,
        "name": grant.name,
        "nonce": grant.nonce,
        "iat": now,
        "exp": now + 3600,
    }
    header = _b64url(json.dumps({"alg": "none", "typ": "JWT"}).encode())
    body = _b64url(json.dumps(claims).encode())
    return {
        "access_token": secrets.token_urlsafe(24),
        "token_type": "Bearer",
        "expires_in": 3599,
        "id_token": f"{header}.{body}.",
    }
