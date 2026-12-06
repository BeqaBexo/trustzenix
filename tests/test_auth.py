"""Accounts (ADR-0015, ADR-0021): Argon2id passwords, lockout, mandatory TOTP + recovery codes, sessions,
CSRF, step-up, reset."""

from __future__ import annotations

from collections.abc import AsyncIterator
from datetime import timedelta

import httpx
import pytest
from sqlmodel import select

from control_plane import clock, db, tenancy
from control_plane.auth import passwords
from control_plane.auth import service as accounts
from control_plane.models import AuditLog, User
from control_plane.seed import seed
from tests.harness import System, build_system
from tests.identity import code, csrf, onboard, sign_in
from tests.test_api import _client

pytestmark = pytest.mark.db
EMAIL, PASSWORD = "nino@sadarbazo.example", "correct horse battery staple"


def test_password_policy_follows_nist() -> None:
    assert passwords.policy_error("short") == "password_too_short"
    assert passwords.policy_error("x" * 129) == "password_too_long"
    assert passwords.policy_error("password1234") == "password_common"
    assert passwords.policy_error("nino-secret-words", "nino@sadarbazo.example") == "password_context"
    assert passwords.policy_error("no rules, just a long phrase") is None  # no composition rules


@pytest.fixture
async def system(pg: None, migrated: str, tmp_path) -> System:
    sys_ = build_system(tmp_path, migrated, owner_password=PASSWORD)
    assert (await seed(sys_.ctx, sys_.enter_card))["status"] == "active"
    return sys_


@pytest.fixture
async def secret(system: System) -> str:
    return await onboard(system.ctx, EMAIL)


@pytest.fixture
async def browser(system: System) -> AsyncIterator[httpx.AsyncClient]:
    async with _client(system, auth=False) as c:
        yield c


async def _password(c: httpx.AsyncClient, password: str = PASSWORD) -> httpx.Response:
    return await c.post("/auth/login", json={"email": EMAIL.upper(), "password": password})


async def _events(name: str) -> list[AuditLog]:
    with tenancy.use(None):
        async with db.session_scope() as s:
            return list((await s.exec(select(AuditLog).where(AuditLog.event == name))).all())


async def _owner() -> User:
    async with db.session_scope() as s:
        return (await s.exec(select(User).where(User.email == EMAIL))).one()


async def test_password_is_only_the_first_step(browser: httpx.AsyncClient, secret: str) -> None:
    owner = await _owner()
    assert owner.password_hash
    assert owner.password_hash.startswith("$argon2id$")
    assert secret not in (owner.totp_secret_enc or "")
    wrong = await _password(browser, "not the password at all")
    unknown = await browser.post("/auth/login", json={"email": "who@else.example", "password": PASSWORD})
    assert wrong.status_code == unknown.status_code == 401
    assert wrong.json()["detail"] == unknown.json()["detail"]
    ok = await _password(browser)
    assert ok.json()["next"] == "mfa"
    assert "httponly" in ok.headers["set-cookie"].lower()
    cookie = ok.headers["set-cookie"].lower()
    assert "max-age" not in cookie  # closing the browser signs out
    assert "expires" not in cookie
    assert (await browser.get("/mandates/active")).status_code == 401  # a password alone opens nothing
    assert (await browser.post("/auth/login/mfa", json={"code": "000000"})).status_code == 401
    assert (await browser.post("/auth/login/mfa", json={"code": "999999"})).status_code == 401  # not demo
    assert (await browser.post("/auth/login/mfa", json={"code": code(secret)})).json()["next"] == "app"
    me = (await browser.get("/auth/me")).json()
    assert (me["authenticated"], me["user"]["email"], me["user"]["totp"]) == (True, EMAIL, True)
    assert me["user"]["company"]["slug"] == "sadarbazo"
    assert (await browser.get("/mandates/active")).status_code == 200


async def test_five_failures_lock_the_password_even_when_right(
    browser: httpx.AsyncClient, secret: str
) -> None:
    for _ in range(5):
        assert (await _password(browser, "wrong password guess")).status_code == 401
    locked = await _password(browser)
    assert (locked.status_code, locked.json()["code"]) == (429, "login_locked")
    assert len(await _events("auth.failed")) == 5
    clock.freeze(clock.now() + timedelta(minutes=16))
    assert (await _password(browser)).status_code == 200


async def test_five_wrong_codes_lock_the_second_step(browser: httpx.AsyncClient, secret: str) -> None:
    await _password(browser)
    for _ in range(5):
        assert (await browser.post("/auth/login/mfa", json={"code": "123456"})).status_code == 401
    locked = await browser.post("/auth/login/mfa", json={"code": code(secret)})
    assert (locked.status_code, locked.json()["code"]) == (429, "mfa_locked")
    clock.freeze(clock.now() + timedelta(minutes=16))
    assert (await browser.post("/auth/login/mfa", json={"code": code(secret)})).status_code == 401  # expired
    await _password(browser)
    assert (await browser.post("/auth/login/mfa", json={"code": code(secret)})).status_code == 200


async def test_codes_cannot_be_replayed(browser: httpx.AsyncClient, secret: str) -> None:
    await _password(browser)
    used = code(secret)
    assert (await browser.post("/auth/login/mfa", json={"code": used})).status_code == 200
    replay = await browser.post("/auth/step-up", json={"code": used}, headers=await csrf(browser))
    assert replay.status_code == 401  # the same time-step is never accepted twice


async def test_a_recovery_code_works_once(browser: httpx.AsyncClient, secret: str) -> None:
    assert (await sign_in(browser, EMAIL, PASSWORD, secret)).status_code == 200
    await browser.post("/auth/step-up", json={"code": code(secret)}, headers=await csrf(browser))
    codes = (await browser.post("/auth/recovery-codes", headers=await csrf(browser))).json()["recovery_codes"]
    assert len(codes) == 10
    await browser.post("/auth/logout")
    await _password(browser)
    used = await browser.post("/auth/login/mfa", json={"code": codes[0].upper()})
    assert used.json()["recovery_used"] is True  # the page then offers to set up a new authenticator
    await browser.post("/auth/logout")
    await _password(browser)
    assert (await browser.post("/auth/login/mfa", json={"code": codes[0]})).status_code == 401
    assert len(await _events("auth.recovery_code_used")) == 1


async def test_sensitive_changes_need_a_fresh_step_up(browser: httpx.AsyncClient, secret: str) -> None:
    await sign_in(browser, EMAIL, PASSWORD, secret)
    clock.freeze(clock.now() + timedelta(minutes=6))  # the sign-in itself counts as a step-up for 5 minutes
    headers = await csrf(browser)
    new = {"password": "another long passphrase here"}
    assert (await browser.post("/auth/password", json=new, headers=headers)).json()[
        "code"
    ] == "step_up_required"
    old_cookie = browser.cookies.get("tzx_session")
    await browser.post("/auth/step-up", json={"code": code(secret)}, headers=headers)
    assert browser.cookies.get("tzx_session") != old_cookie  # session id rotated on step-up
    headers = await csrf(browser)
    assert (await browser.post("/auth/password", json=new, headers=headers)).status_code == 200


async def test_idle_sessions_expire_and_others_can_be_signed_out(
    system: System, browser: httpx.AsyncClient, secret: str
) -> None:
    await sign_in(browser, EMAIL, PASSWORD, secret)
    async with _client(system, auth=False) as phone:
        await sign_in(phone, EMAIL, PASSWORD, secret)
        listed = (await browser.get("/auth/sessions")).json()["sessions"]
        assert len(listed) == 2
        assert sum(s["current"] for s in listed) == 1
        await browser.post("/auth/step-up", json={"code": code(secret)}, headers=await csrf(browser))
        out = await browser.post("/auth/sessions/revoke-others", headers=await csrf(browser))
        assert out.json()["revoked"] == 1
        assert (await phone.get("/mandates/active")).status_code == 401
    clock.freeze(clock.now() + timedelta(minutes=31))
    assert (await browser.get("/mandates/active")).status_code == 401  # 30 min idle


async def test_password_reset_is_single_use_and_signs_out_everywhere(
    browser: httpx.AsyncClient, secret: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    tokens: list[str] = []
    original = accounts.issue_token

    async def spy(s, user, purpose):  # type: ignore[no-untyped-def]
        tokens.append(await original(s, user, purpose))
        return tokens[-1]

    monkeypatch.setattr(accounts, "issue_token", spy)
    await sign_in(browser, EMAIL, PASSWORD, secret)
    assert (await browser.post("/auth/password/forgot", json={"email": "nobody@x.example"})).json() == {
        "ok": True
    }
    assert tokens == []  # same answer, no link for an unknown account
    await browser.post("/auth/password/forgot", json={"email": EMAIL})
    body = {"token": tokens[0], "password": "brand new long passphrase"}
    assert (await browser.post("/auth/password/reset", json=body)).status_code == 200
    assert (await browser.post("/auth/password/reset", json=body)).json()["code"] == "token_invalid"
    assert (await browser.get("/mandates/active")).status_code == 401  # every session revoked
    assert (await sign_in(browser, EMAIL, "brand new long passphrase", secret)).status_code == 200


async def test_a_password_without_onboarding_reaches_only_onboarding(browser: httpx.AsyncClient) -> None:
    ok = await _password(browser)  # the seeded owner has not finished onboarding (no authenticator yet)
    assert ok.json()["next"] == "onboarding"
    assert (await browser.get("/mandates/active")).status_code == 401
    state = (await browser.get("/onboarding")).json()
    assert (state["step"], state["email"]) == (1, EMAIL)


async def test_outside_demo_there_is_no_demo_entry(pg: None, migrated: str, tmp_path) -> None:
    sys_ = build_system(tmp_path, migrated, owner_password=PASSWORD, demo_mode=False, access_code="code-123")
    await seed(sys_.ctx, sys_.enter_card)
    async with _client(sys_, auth=False) as c:
        assert (await c.post("/auth/demo", json={"access_code": "code-123"})).status_code == 404
        assert (await c.get("/auth/me")).json()["demo_mode"] is False
