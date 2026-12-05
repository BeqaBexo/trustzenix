"""Google sign-in (ADR-0018, ADR-0021 §4): OIDC code flow + PKCE against the simulated Google; Google proves
the email but never replaces the authenticator and never merges into a password account."""

from __future__ import annotations

from urllib.parse import parse_qs, urlparse

import httpx
import pytest
from sqlmodel import select

from control_plane import db, tenancy
from control_plane.auth import google
from control_plane.models import AuditLog, User
from control_plane.seed import seed
from mock_tbc import app as mock
from tests.harness import build_system
from tests.test_api import _client

pytestmark = pytest.mark.db
OWNER = "nino@sadarbazo.example"


@pytest.fixture(autouse=True)
def _google_is_the_mock(monkeypatch: pytest.MonkeyPatch) -> None:
    """The server-to-server token call reaches the simulated Google in-process."""
    monkeypatch.setattr(google, "transport", httpx.ASGITransport(app=mock.app))


async def _google_sign_in(c: httpx.AsyncClient, email: str) -> httpx.Response:
    """Start → the account chooser → back to the callback, like a browser would."""
    start = await c.get("/auth/google/start")
    assert start.status_code == 303
    q = {k: v[0] for k, v in parse_qs(urlparse(start.headers["location"]).query).items()}
    fields = {k: q[k] for k in ("client_id", "redirect_uri", "state", "nonce", "code_challenge")}
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=mock.app), base_url="http://g") as g:
        chosen = await g.post("/mock/google/authorize", data=fields | {"email": email})
    back = parse_qs(urlparse(chosen.headers["location"]).query)
    return await c.get("/auth/google/callback", params={"code": back["code"][0], "state": back["state"][0]})


async def _user(email: str) -> User | None:
    with tenancy.use(None):
        async with db.session_scope() as s:
            return (await s.exec(select(User).where(User.email == email))).first()


async def test_a_new_gmail_signs_up_and_goes_to_onboarding(pg: None, migrated: str, tmp_path) -> None:
    sys_ = build_system(tmp_path, migrated)
    await seed(sys_.ctx, sys_.enter_card)
    async with _client(sys_, auth=False) as c:
        res = await _google_sign_in(c, "Giorgi@Gmail.com")
        assert res.headers["location"].endswith("/login?next=onboarding")
        me = (await c.get("/auth/me")).json()
        assert (me["stage"], me["authenticated"]) == ("onboarding", False)
        assert (await c.get("/mandates/active")).status_code == 401
        assert (await c.get("/onboarding")).json()["email"] == "giorgi@gmail.com"
    user = await _user("giorgi@gmail.com")
    assert user is not None
    assert user.google_sub
    assert user.email_verified_at is not None
    assert user.tenant_id is None  # no company until onboarding creates one


async def test_google_never_merges_into_a_password_account(pg: None, migrated: str, tmp_path) -> None:
    sys_ = build_system(tmp_path, migrated, owner_password="correct horse battery staple")
    await seed(sys_.ctx, sys_.enter_card)
    async with _client(sys_, auth=False) as c:
        res = await _google_sign_in(c, OWNER)
        assert res.headers["location"].endswith("/login?google=link_required")
        assert (await c.get("/auth/me")).json()["stage"] is None
    with tenancy.use(None):
        async with db.session_scope() as s:
            assert (
                await s.exec(select(AuditLog).where(AuditLog.event == "auth.google_merge_refused"))
            ).first()


async def test_a_pilot_allowlist_and_a_forged_state_are_refused(pg: None, migrated: str, tmp_path) -> None:
    sys_ = build_system(tmp_path, migrated, google_allowed_emails=["giorgi@gmail.com"])
    await seed(sys_.ctx, sys_.enter_card)
    async with _client(sys_, auth=False) as c:
        res = await _google_sign_in(c, "stranger@gmail.com")
        assert res.headers["location"].endswith("/login?google=not_allowed")
        forged = await c.get("/auth/google/callback", params={"code": "x", "state": "not-mine"})
        assert forged.headers["location"].endswith("/login?google=expired")
    assert await _user("stranger@gmail.com") is None


async def test_google_is_off_without_configuration_outside_demo(pg: None, migrated: str, tmp_path) -> None:
    sys_ = build_system(tmp_path, migrated, demo_mode=False)
    await seed(sys_.ctx, sys_.enter_card)
    async with _client(sys_, auth=False) as c:
        assert (await c.get("/auth/me")).json()["google_login"] is False
        assert (await c.get("/auth/google/start")).headers["location"].endswith("/login?google=off")
