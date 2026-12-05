"""Identity concepts and rules (ADR-0021). Pure: no framework, no database, no clock of its own."""

from __future__ import annotations

import re
import secrets
import unicodedata
from dataclasses import dataclass
from datetime import date
from enum import IntEnum

CONSENT_VERSION = "v0-draft"  # the legal texts must be reviewed by a lawyer before launch
CONSENT_KINDS = ("terms", "privacy", "marketing")
REQUIRED_CONSENTS = frozenset({"terms", "privacy"})
LEGAL_FORMS = ("llc", "jsc", "ie", "other")  # შპს, სს, ი/მ, სხვა
JOB_TITLES = ("director", "owner", "finance", "procurement", "other")
INDUSTRIES = ("horeca", "construction", "retail", "it", "manufacturing", "services", "other")
SIZE_BANDS = ("1-10", "11-50", "51-200", "200+")
LANGS = ("ka", "en")
ADULT_AGE = 18
DEMO_CODE = "999999"
_EMAIL = re.compile(r"^[^@\s]{1,64}@[^@\s]+\.[^@\s]{2,}$")
_GE_PHONE = re.compile(r"^\+995\d{9}$")


class IdentityError(Exception):
    """A rule was broken. `code` is stable and maps to a translated message in the UI."""

    def __init__(self, code: str, status: int = 422, **extra: object) -> None:
        super().__init__(code)
        self.code = code
        self.status = status
        self.extra = extra


class Step(IntEnum):
    """Onboarding, one question per screen (ADR-0021 §5)."""

    PROFILE = 1
    ACCOUNT_TYPE = 2
    DETAILS = 3
    PHONE = 4
    CONSENTS = 5
    AUTHENTICATOR = 6
    TEAM = 7
    DONE = 8


TOTAL_STEPS = Step.TEAM


def normalise_email(email: str) -> str:
    value = email.strip().casefold()
    if len(value) > 254 or not _EMAIL.match(value):
        raise IdentityError("email_invalid")
    return value


def normalise_phone(raw: str) -> str:
    """Georgian numbers only, as +995XXXXXXXXX (spaces, dashes and a leading 00 are tolerated)."""
    digits = re.sub(r"[\s\-()]", "", raw)
    if digits.startswith("00"):
        digits = "+" + digits[2:]
    if digits.startswith("995"):
        digits = "+" + digits
    if not digits.startswith("+"):
        digits = "+995" + digits.lstrip("0")
    if not _GE_PHONE.match(digits):
        raise IdentityError("phone_invalid")
    return digits


def check_id_code(code: str, legal_form: str) -> str:
    """Company ID: 9 digits. An individual entrepreneur's ID is the 11-digit personal number."""
    value = code.strip()
    wanted = 11 if legal_form == "ie" else 9
    if not (value.isdigit() and len(value) == wanted):
        raise IdentityError("id_code_invalid")
    return value


def check_adult(birth: date, today: date) -> date:
    if birth > today:
        raise IdentityError("birth_date_invalid")
    years = today.year - birth.year - ((today.month, today.day) < (birth.month, birth.day))
    if years < ADULT_AGE:
        raise IdentityError("under_age")
    if years > 120:
        raise IdentityError("birth_date_invalid")
    return birth


def check_name(value: str, *, field: str) -> str:
    name = " ".join(value.split())
    if not 1 <= len(name) <= 80:
        raise IdentityError(f"{field}_invalid")
    return name


def one_of(value: str, allowed: tuple[str, ...], *, field: str) -> str:
    if value not in allowed:
        raise IdentityError(f"{field}_invalid")
    return value


_KA_LATIN = dict(
    zip(
        "აბგდევზთიკლმნოპჟრსტუფქღყშჩცძწჭხჯჰ",
        (
            "a",
            "b",
            "g",
            "d",
            "e",
            "v",
            "z",
            "t",
            "i",
            "k",
            "l",
            "m",
            "n",
            "o",
            "p",
            "zh",
            "r",
            "s",
            "t",
            "u",
            "p",
            "k",
            "gh",
            "q",
            "sh",
            "ch",
            "ts",
            "dz",
            "ts",
            "ch",
            "kh",
            "j",
            "h",
        ),
        strict=True,
    )
)


def slug_base(label: str) -> str:
    """A readable URL part for a company name: Georgian transliterated, lower-case, 3–24 characters."""
    latin = "".join(_KA_LATIN.get(ch, ch) for ch in label.casefold())
    latin = unicodedata.normalize("NFKD", latin).encode("ascii", "ignore").decode()  # café → cafe
    base = re.sub(r"[^a-z0-9]+", "-", latin).strip("-")[:24].strip("-")
    for prefix in ("shps-", "ss-", "llc-", "jsc-"):
        base = base.removeprefix(prefix)
    return base if len(base) >= 3 else "co"


def mask_personal_no(number: str) -> str:
    return "•" * 8 + number[-3:]


def mask_phone(phone: str) -> str:
    return phone[:6] + "•••" + phone[-3:] if len(phone) > 9 else "•••"


@dataclass(frozen=True)
class DemoRule:
    """999999 opens the second step only when all three hold (ADR-0021 §3)."""

    demo_mode: bool
    account_is_demo: bool
    payments_are_test: bool
    expected: str = DEMO_CODE  # platform_settings auth.demo_code; empty = off

    def allows(self, code: str) -> bool:
        on = self.demo_mode and self.account_is_demo and self.payments_are_test and bool(self.expected)
        return on and secrets.compare_digest(self.expected, code.strip())


@dataclass(frozen=True)
class CompanyDetails:
    """What a person states about a company (KYB, ADR-0021 §5); checked again by the platform admin."""

    legal_form: str
    id_code: str
    name: str
    legal_address: str
    job_title: str
    industry: str
    size_band: str


def company_details(form: dict[str, object]) -> CompanyDetails:
    legal_form = one_of(str(form.get("legal_form", "")), LEGAL_FORMS, field="legal_form")
    details = CompanyDetails(
        legal_form=legal_form,
        id_code=check_id_code(str(form.get("id_code", "")), legal_form),
        name=check_name(str(form.get("name", "")), field="company_name"),
        legal_address=check_name(str(form.get("legal_address", "")), field="legal_address"),
        job_title=one_of(str(form.get("job_title", "")), JOB_TITLES, field="job_title"),
        industry=one_of(str(form.get("industry", "")), INDUSTRIES, field="industry"),
        size_band=one_of(str(form.get("size_band", "")), SIZE_BANDS, field="size_band"),
    )
    if form.get("representative") is not True:
        raise IdentityError("representative_required")
    return details


def next_step(current: Step, *, is_company: bool) -> Step:
    """The step after `current`; individuals skip the team step."""
    step = Step(current + 1)
    if step == Step.TEAM and not is_company:
        return Step.DONE
    return step
