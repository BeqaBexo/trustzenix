"""Sign-up, onboarding and the demo (ADR-0021)."""

from __future__ import annotations

from collections.abc import AsyncIterator
from datetime import date, timedelta

import httpx
import pyotp
import pytest
from sqlalchemy import text
from sqlmodel import select

from control_plane import clock, db, tenancy
from control_plane.identity import cleanup, domain
from control_plane.identity.domain import DemoRule, IdentityError
from control_plane.identity.infrastructure import senders
from control_plane.identity.ports import Message
from control_plane.models import AuditLog, Consent, Membership, Tenant, User
from control_plane.seed import seed
from tests.harness import System, build_system
from tests.identity import PHONE, demo_sign_in, onboard
from tests.test_api import _client

pytestmark = pytest.mark.db
NEW, PASSWORD = "lasha@kalaki.example", "a long and private passphrase"


# ── domain rules (no database) ─────────────────────────────────────────────────────────────────────────
def test_demo_code_needs_all_three_conditions() -> None:
    assert DemoRule(True, True, True).allows("999999")
    assert not DemoRule(False, True, True).allows("999999")  # not demo mode
    assert not DemoRule(True, False, True).allows("999999")  # a real account
    assert not DemoRule(True, True, False).allows("999999")  # live payments
    assert not DemoRule(True, True, True).allows("123456")


def test_identity_inputs_are_checked() -> None:
    assert domain.normalise_phone("555 12-34-56") == "+995555123456"
    assert domain.normalise_phone("00995555123456") == "+995555123456"
    for bad in ("12345", "+15551234567"):
        with pytest.raises(IdentityError):
            domain.normalise_phone(bad)
    assert domain.check_id_code("404123456", "llc") == "404123456"
    with pytest.raises(IdentityError):
        domain.check_id_code("404123456", "ie")  # an individual entrepreneur uses the 11-digit number
    today = date(2026, 12, 5)
    assert domain.check_adult(date(2008, 12, 5), today)
    with pytest.raises(IdentityError, match="under_age"):
        domain.check_adult(date(2008, 12, 6), today)


# ── HTTP ───────────────────────────────────────────────────────────────────────────────────────────────
@pytest.fixture
async def system(pg: None, migrated: str, tmp_path) -> System:
    sys_ = build_system(tmp_path, migrated, owner_password=PASSWORD)
    await seed(sys_.ctx, sys_.enter_card)
    return sys_


@pytest.fixture
def outbox(monkeypatch: pytest.MonkeyPatch) -> list[Message]:
    sent: list[Message] = []

    async def capture(self, message: Message) -> None:  # type: ignore[no-untyped-def]
        sent.append(message)

    monkeypatch.setattr(senders.ConsoleSender, "send", capture)
    return sent


@pytest.fixture
async def browser(system: System) -> AsyncIterator[httpx.AsyncClient]:
    async with _client(system, auth=False) as c:
        yield c


def _last_code(outbox: list[Message], template: str) -> str:
    return next(m.values["code"] for m in reversed(outbox) if m.template == template)


async def _signed_up(c: httpx.AsyncClient, outbox: list[Message]) -> None:
    assert (await c.post("/auth/signup", json={"email": NEW, "password": PASSWORD})).status_code == 200
    verified = await c.post(
        "/auth/signup/verify", json={"email": NEW, "code": _last_code(outbox, "email_code")}
    )
    assert verified.json()["next"] == "onboarding"


async def _csrf(c: httpx.AsyncClient) -> dict[str, str]:
    return {"X-CSRF-Token": (await c.get("/auth/me")).json()["csrf_token"]}


async def test_signup_answers_the_same_for_a_taken_email(browser: httpx.AsyncClient, outbox: list) -> None:
    taken = await browser.post("/auth/signup", json={"email": "nino@sadarbazo.example", "password": PASSWORD})
    fresh = await browser.post("/auth/signup", json={"email": NEW, "password": PASSWORD})
    assert taken.json() == fresh.json() == {"ok": True, "next": "verify_email"}
    assert [m.template for m in outbox] == ["signup_attempt", "email_code"]  # the owner is told, quietly
    bot = await browser.post(
        "/auth/signup", json={"email": "b@x.example", "password": PASSWORD, "website": "x"}
    )
    assert bot.json() == fresh.json()
    with tenancy.use(None):
        async with db.session_scope() as s:
            assert (await s.exec(select(User).where(User.email == "b@x.example"))).first() is None


async def test_email_code_is_hashed_and_dies_after_five_misses(
    browser: httpx.AsyncClient, outbox: list
) -> None:
    await browser.post("/auth/signup", json={"email": NEW, "password": PASSWORD})
    right = _last_code(outbox, "email_code")
    with tenancy.use(None):
        async with db.session_scope() as s:
            stored = (await s.exec(text("SELECT code_hmac FROM one_time_codes"))).scalar_one()  # type: ignore[call-overload]
    assert right not in stored
    wrong = "000000" if right != "000000" else "111111"
    for _ in range(5):
        assert (
            await browser.post("/auth/signup/verify", json={"email": NEW, "code": wrong})
        ).status_code == 401
    dead = await browser.post("/auth/signup/verify", json={"email": NEW, "code": right})
    assert dead.status_code == 401  # the code is spent: ask for a new one
    await browser.post("/auth/signup/resend", json={"email": NEW})
    again = await browser.post(
        "/auth/signup/verify", json={"email": NEW, "code": _last_code(outbox, "email_code")}
    )
    assert again.status_code == 200


async def test_onboarding_a_company_end_to_end(browser: httpx.AsyncClient, outbox: list) -> None:
    await _signed_up(browser, outbox)
    h = await _csrf(browser)
    assert (await browser.get("/mandates/active")).status_code == 401  # onboarding only
    skip = await browser.post("/onboarding/phone", json={"phone": PHONE}, headers=h)
    assert skip.json()["code"] == "step_locked"  # steps cannot be skipped
    profile = {"first_name": "Lasha", "last_name": "Kalandadze", "lang": "ka"}
    assert (await browser.post("/onboarding/profile", json=profile, headers=h)).json()["step"] == 2
    kind = {"account_type": "company"}
    assert (await browser.post("/onboarding/account-type", json=kind, headers=h)).json()["step"] == 3
    company = {
        "id_code": "404123456",
        "name": "შპს კალაკი",
        "legal_form": "llc",
        "legal_address": "თბილისი, ჭავჭავაძის 1",
        "job_title": "director",
        "industry": "horeca",
        "size_band": "11-50",
        "representative": True,
    }
    assert (await browser.post("/onboarding/company", json=company, headers=h)).json()["step"] == 4
    sent = await browser.post("/onboarding/phone", json={"phone": "555 98 76 54"}, headers=h)
    assert sent.json()["phone"].endswith("654")
    code = _last_code(outbox, "phone_code")
    assert (await browser.post("/onboarding/phone/verify", json={"code": code}, headers=h)).json()[
        "step"
    ] == 5
    no = await browser.post("/onboarding/consents", json={"terms": True, "privacy": False}, headers=h)
    assert no.json()["code"] == "consents_required"
    yes = {"terms": True, "privacy": True, "marketing": False}
    assert (await browser.post("/onboarding/consents", json=yes, headers=h)).json()["step"] == 6
    begun = (await browser.post("/onboarding/authenticator/begin", headers=h)).json()
    totp = pyotp.TOTP(begun["secret"]).at(clock.now())
    codes = (await browser.post("/onboarding/authenticator/confirm", json={"code": totp}, headers=h)).json()
    assert len(codes["recovery_codes"]) == 10
    early = await browser.post("/onboarding/finish", headers=h)
    assert early.json()["code"] == "onboarding_incomplete"
    assert (await browser.post("/onboarding/authenticator/stored", json={"stored": True}, headers=h)).json()[
        "step"
    ] == 7
    assert (await browser.post("/onboarding/team/skip", headers=h)).json()["step"] == 8
    done = await browser.post("/onboarding/finish", headers=h)
    assert done.json()["next"] == "app"
    me = (await browser.get("/auth/me")).json()
    assert me["authenticated"]
    assert me["user"]["company"]["verified"] is False  # Basic limits until the platform checks the registry
    assert (await browser.get("/mandates/active")).status_code == 200
    with tenancy.use(None):
        async with db.session_scope() as s:
            user = (await s.exec(select(User).where(User.email == NEW))).one()
            tenant = await s.get(Tenant, user.tenant_id)
            assert tenant is not None
            assert (tenant.id_code, tenant.plan_id, tenant.status) == ("404123456", "basic", "unverified")
            assert (await s.exec(select(Membership).where(Membership.user_id == user.id))).one()
            consents = (await s.exec(select(Consent).where(Consent.user_id == user.id))).all()
            assert {c.kind for c in consents} == {"terms", "privacy"}
            assert all(c.doc_version == "v0-draft" and c.ip for c in consents)


async def test_a_verified_phone_belongs_to_one_person(
    system: System, browser: httpx.AsyncClient, outbox: list
) -> None:
    await onboard(system.ctx, "nino@sadarbazo.example")  # holds PHONE
    await _signed_up(browser, outbox)
    h = await _csrf(browser)
    await browser.post(
        "/onboarding/profile", json={"first_name": "L", "last_name": "K", "lang": "en"}, headers=h
    )
    await browser.post("/onboarding/account-type", json={"account_type": "individual"}, headers=h)
    minor = await browser.post("/onboarding/individual", json={"birth_date": "2015-01-01"}, headers=h)
    assert minor.json()["code"] == "under_age"
    assert (
        await browser.post("/onboarding/individual", json={"birth_date": "1990-01-01"}, headers=h)
    ).json()["step"] == 4
    taken = await browser.post("/onboarding/phone", json={"phone": PHONE}, headers=h)
    assert taken.json()["code"] == "phone_unavailable"


async def test_each_visitor_gets_a_separate_demo_that_expires(system: System) -> None:
    async with _client(system, auth=False) as one, _client(system, auth=False) as two:
        await demo_sign_in(one)
        await demo_sign_in(two)
        a = (await one.get("/auth/me")).json()["user"]["company"]
        b = (await two.get("/auth/me")).json()["user"]["company"]
    assert a["is_demo"]
    assert b["is_demo"]
    assert a["slug"] != b["slug"]
    clock.freeze(clock.now() + timedelta(hours=25))
    await cleanup.purge_once()
    with tenancy.use(None):
        async with db.session_scope() as s:
            demos = (await s.exec(select(Tenant).where(Tenant.is_demo))).all()
            assert demos == []
            assert (await s.exec(select(User).where(User.is_demo))).all() == []
            assert await s.get(Tenant, "tenant_sadarbazo") is not None  # real companies are untouched
            assert (await s.exec(select(AuditLog).where(AuditLog.event == "auth.demo_started"))).all() == []


async def test_999999_does_not_open_a_demo_when_payments_are_live(system: System) -> None:
    async with _client(system, auth=False) as c:
        await c.post("/auth/demo", json={})
        system.ctx.settings.payment_provider = "tbc"  # type: ignore[misc]
        system.ctx.settings.tbc_base_url = "https://api.tbcbank.ge"  # type: ignore[misc]
        assert (await c.post("/auth/login/mfa", json={"code": "999999"})).status_code == 401


def test_mail_goes_over_tls_except_to_a_local_test_mailbox() -> None:
    from control_plane.config import Settings

    remote = senders.SmtpSender(Settings(_env_file=None, smtp_host="smtp.example.com"))  # type: ignore[call-arg]
    local = senders.SmtpSender(Settings(_env_file=None, smtp_host="mailpit"))  # type: ignore[call-arg]
    assert (remote.local, local.local) == (False, True)
    assert isinstance(senders.sender(Settings(_env_file=None)), senders.ConsoleSender)  # type: ignore[call-arg]


def test_sign_in_settings_fall_back_to_safe_values() -> None:
    from control_plane.identity import settings as conf

    assert conf.number("auth.email_code.attempts", "7") == 7
    assert conf.number("auth.email_code.attempts", "500") == 5  # out of range → default
    assert conf.number("auth.phone_code.ttl_min", "abc") == 10
    assert conf.code("123456") == "123456"
    assert conf.code("12ab") == conf.code("") == ""  # not 6 digits → off
    assert conf.code_rule("email_verify", {}).ttl == timedelta(minutes=15)


async def _set(key: str, value: str) -> None:
    with tenancy.use(None):
        async with db.session_scope() as s:
            await s.exec(  # type: ignore[call-overload]
                text(
                    "INSERT INTO platform_settings (key, value) VALUES (:k, :v) "
                    "ON CONFLICT (key) DO UPDATE SET value = :v"
                ).bindparams(k=key, v=value)
            )


async def test_the_test_code_from_the_database_confirms_the_email(
    browser: httpx.AsyncClient, outbox: list
) -> None:
    await browser.post("/auth/signup", json={"email": NEW, "password": PASSWORD})
    off = await browser.post("/auth/signup/verify", json={"email": NEW, "code": "999999"})
    assert off.status_code == 401  # no row = off
    await _set("auth.test_code", "424242")
    assert (
        await browser.post("/auth/signup/verify", json={"email": NEW, "code": "999999"})
    ).status_code == 401
    ok = await browser.post("/auth/signup/verify", json={"email": NEW, "code": "424242"})
    assert ok.status_code == 200


def test_the_test_code_is_refused_with_live_payments() -> None:
    from control_plane.identity.ports import Deps, Policy
    from control_plane.identity.use_cases.common import test_code_accepted

    live = Deps(None, None, None, None, None, None, Policy(True, False, ""))  # type: ignore[arg-type]
    test = Deps(None, None, None, None, None, None, Policy(True, True, ""))  # type: ignore[arg-type]
    values = {"auth.test_code": "999999"}
    assert not test_code_accepted(live, values, "999999")
    assert test_code_accepted(test, values, "999999")
    assert not test_code_accepted(test, {"auth.test_code": ""}, "999999")


async def test_a_demo_visitor_gets_the_four_industry_companies(system: System) -> None:
    async with _client(system, auth=False) as c:
        await demo_sign_in(c)
        listed = (await c.get("/companies")).json()["companies"]
    assert [x["profile"] for x in listed] == [  # only the demo companies, in the list's order (catalog.json)
        "FASHION_DISCOUNT",
        "IMPORT_LANDED_COST",
        "CRYPTO_DIP_REVERSAL",
        "AUTO_AUCTION_AI",
    ]
    assert all(x["is_demo"] for x in listed)
    assert listed[0]["website"] == "https://dressup.ge"
    assert listed[0]["current"]  # the demo opens in the first company
    clock.freeze(clock.now() + timedelta(hours=25))
    await cleanup.purge_once()
    with tenancy.use(None):
        async with db.session_scope() as s:
            assert (await s.exec(select(Tenant).where(Tenant.is_demo))).all() == []


async def test_the_demo_shows_only_flagged_industries(system: System) -> None:
    with tenancy.use(None):
        async with db.session_scope() as s:
            await s.exec(text("UPDATE demo_companies SET show_in_demo = false WHERE key = 'AUTO_IMPORT'"))  # type: ignore[call-overload]
    async with _client(system, auth=False) as c:
        await demo_sign_in(c)
        listed = (await c.get("/companies")).json()["companies"]
    assert [x["profile"] for x in listed] == ["FASHION_DISCOUNT", "IMPORT_LANDED_COST", "CRYPTO_DIP_REVERSAL"]
