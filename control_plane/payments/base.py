"""Payment provider interface (spec §10.5). A new rail (invoice, bank transfer) is a new adapter."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Protocol

# Statuses after which polling stops (§2.2).
TERMINAL_FOR_POLLING = frozenset(
    {"Succeeded", "Failed", "Expired", "WaitingConfirm", "Returned", "PartialReturned"}
)
HELD = "WaitingConfirm"


class PaymentError(Exception):
    """Base class. `unknown=True` means the bank's state is unknown: never treat it as paid or failed."""

    unknown = False


class PaymentRejected(PaymentError):
    """The bank answered with a definite error (problem+json 4xx)."""

    def __init__(self, status: int, title: str, detail: str, result_code: str | None = None) -> None:
        super().__init__(f"{status} {title}: {detail}")
        self.status, self.title, self.detail, self.result_code = status, title, detail, result_code


class PaymentUnknown(PaymentError):
    """Timeout / network error / 5xx: the operation may or may not have happened (§8.2, E6)."""

    unknown = True


@dataclass(frozen=True)
class PaymentStatus:
    pay_id: str
    status: str
    amount_minor: int
    confirmed_minor: int = 0
    returned_minor: int = 0
    rec_id: str | None = None
    card_mask: str | None = None
    extra: str | None = None
    extra2: str | None = None
    approval_url: str | None = None
    raw: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class CreatePayment:
    """Hosted-page payment (card binding or redirect mode)."""

    amount_minor: int
    merchant_payment_id: str
    extra: str
    extra2: str
    description: str
    language: str
    pre_auth: bool = True
    save_card: bool = False
    save_card_to_date: str | None = None  # MMYY
    return_url: str = ""


@dataclass(frozen=True)
class ExecutePayment:
    """Merchant-initiated payment with the saved card (Human-Not-Present, §6.5)."""

    rec_id: str
    amount_minor: int
    merchant_payment_id: str
    extra: str
    extra2: str
    pre_auth: bool = True


class PaymentProvider(Protocol):
    name: str

    async def create_payment(self, req: CreatePayment, *, scenario: str | None = None) -> PaymentStatus: ...

    async def execute(self, req: ExecutePayment, *, scenario: str | None = None) -> PaymentStatus: ...

    async def get_status(self, pay_id: str) -> PaymentStatus: ...

    async def complete(self, pay_id: str, amount_minor: int) -> PaymentStatus: ...

    async def cancel(self, pay_id: str, amount_minor: int | None) -> None: ...

    async def delete_card(self, rec_id: str) -> None: ...
