"""Pydantic v2 request bodies. Strict: unknown fields are rejected; amounts are decimal strings."""

from __future__ import annotations

from decimal import Decimal
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

from control_plane.mandates.schema import MandateTerms
from control_plane.merchant_import.csv_catalog import valid_georgian_iban


class _In(BaseModel):
    model_config = ConfigDict(extra="forbid")


_EMAIL = r"^[^@\s]{1,64}@[^@\s]{1,190}\.[^@\s]{2,63}$"


class CodeIn(_In):
    """A 6-digit TOTP code, a recovery code (xxxxx-xxxxx) or, in demo mode, the shared test code."""

    code: str = Field(min_length=4, max_length=20)


class StepUpIn(_In):
    code: str | None = Field(default=None, min_length=4, max_length=20)
    password: str | None = Field(default=None, min_length=1, max_length=128)


class NewPasswordIn(_In):
    password: str = Field(min_length=1, max_length=128)  # policy (12+, not common) is checked by the service


class ForgotIn(_In):
    email: str = Field(min_length=3, max_length=254, pattern=_EMAIL)


class ResetIn(_In):
    token: str = Field(min_length=20, max_length=100)
    password: str = Field(min_length=1, max_length=128)


class ParseMandate(_In):
    text: str = Field(min_length=3, max_length=2000)
    lang: Literal["ka", "en"] = "ka"


class CreateMandate(_In):
    terms: MandateTerms


class Revoke(_In):
    reason: str = Field(default="revoked by owner", max_length=300)


class StartRun(_In):
    request: str = Field(min_length=2, max_length=1000)
    lang: Literal["ka", "en"] = "ka"


class Approve(_In):
    otp: str | None = Field(default=None, pattern=r"^\d{4}$")


class Reject(_In):
    reason: str = Field(default="", max_length=300)


class DeliveredLine(_In):
    sku: str = Field(max_length=64)
    qty: int = Field(ge=0, le=100000)


class Delivery(_In):
    delivered: list[DeliveredLine]
    evidence: str | None = Field(default=None, max_length=500)


class SimulateDelivery(_In):
    mode: Literal["full", "partial", "none"] = "full"


class RefundIn(_In):
    amount: Decimal = Field(gt=0, decimal_places=2)
    reason: str = Field(min_length=2, max_length=300)


class KillSwitchIn(_In):
    engaged: bool
    reason: str = Field(default="", max_length=300)


class Callback(BaseModel):
    model_config = ConfigDict(extra="ignore")
    PaymentId: str = Field(min_length=1, max_length=100)


class NotificationSettings(_In):
    quiet_hours: dict[str, str] = Field(default_factory=dict)
    events: dict[str, list[Literal["web", "sms", "telegram"]]] = Field(default_factory=dict)


class PhoneIn(_In):
    phone: str = Field(pattern=r"^\+995\d{9}$")


class OtpIn(_In):
    code: str = Field(pattern=r"^\d{4}$")


class AskIn(_In):
    """ZenixBot question (ADR-0009)."""

    question: str = Field(min_length=1, max_length=500)
    lang: Literal["ka", "en"] = "ka"


class MerchantImportIn(_In):
    """CSV → MCP (ADR-0013). The CSV is text (the browser reads the file); size is re-checked in bytes."""

    csv: str = Field(min_length=1, max_length=262_144)
    name_ka: str = Field(min_length=2, max_length=80)
    name_en: str = Field(min_length=2, max_length=80, pattern=r"^[A-Za-z0-9][A-Za-z0-9 &'.,-]*$")
    payee: str = Field(pattern=r"^GE\d{2}[A-Z]{2}\d{16}$")
    dry_run: bool = True

    @field_validator("payee")
    @classmethod
    def _iban(cls, value: str) -> str:
        if not valid_georgian_iban(value):
            raise ValueError("IBAN checksum does not match")
        return value
