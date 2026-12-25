"""What a payment provider says, in one vocabulary, and what follows from it."""

from dataclasses import dataclass
from enum import StrEnum
from uuid import UUID

from ticketing.core.orders import HOLDING, OrderStatus


class Provider(StrEnum):
    LIQPAY = "liqpay"
    MONOBANK = "monobank"


class PaymentStatus(StrEnum):
    CREATED = "created"  # ours only; the provider may not know it yet
    PENDING = "pending"
    SUCCEEDED = "succeeded"
    FAILED = "failed"
    EXPIRED = "expired"


FINAL = frozenset({PaymentStatus.SUCCEEDED, PaymentStatus.FAILED, PaymentStatus.EXPIRED})

# How much an answer settles. A failed payment can still succeed: a buyer whose first card is
# declined tries another one on the same page. Nothing undoes a success but a refund.
_SETTLES = {
    PaymentStatus.CREATED: 0,
    PaymentStatus.PENDING: 1,
    PaymentStatus.FAILED: 2,
    PaymentStatus.EXPIRED: 3,
    PaymentStatus.SUCCEEDED: 4,
}


class RefundStatus(StrEnum):
    REQUESTED = "requested"
    SENT = "sent"  # the provider has been asked, and its answer may have been lost
    SUCCEEDED = "succeeded"
    FAILED = "failed"


class RefundReason(StrEnum):
    BUYER_REQUEST = "buyer_request"
    EVENT_CANCELLED = "event_cancelled"
    LATE_PAYMENT = "late_payment"
    PAID_TWICE = "paid_twice"
    WRONG_AMOUNT = "wrong_amount"


@dataclass(frozen=True, slots=True)
class RefundReport:
    """One refund as the provider sees it. `refund_id` is None where it does not repeat ours."""

    refund_id: UUID | None
    status: RefundStatus
    amount_kop: int


@dataclass(frozen=True, slots=True)
class PaymentReport:
    """A payment as the provider sees it, from a callback, a status request or a statement."""

    provider: Provider
    payment_id: UUID
    provider_ref: str
    status: PaymentStatus
    amount_kop: int
    failure: str | None = None
    refunded_kop: int = 0
    refunds: tuple[RefundReport, ...] = ()


@dataclass(frozen=True, slots=True)
class PayForm:
    """How the buyer's browser gets to the provider's page."""

    method: str
    url: str
    fields: dict[str, str]


class Outcome(StrEnum):
    """What to do with an order when money for it has arrived."""

    SETTLE = "settle"  # the places are still held for it
    RETAKE = "retake"  # the hold is gone: take the same places again, or give the money back
    REFUND = "refund"


def on_money(
    order: OrderStatus, *, expected_kop: int, received_kop: int, event_on: bool
) -> tuple[Outcome, RefundReason | None]:
    """Every order gets its tickets or its money back; this says which."""
    if received_kop != expected_kop:
        return Outcome.REFUND, RefundReason.WRONG_AMOUNT
    if not event_on:
        return Outcome.REFUND, RefundReason.EVENT_CANCELLED
    if order in HOLDING:
        return Outcome.SETTLE, None
    if order is OrderStatus.EXPIRED:
        return Outcome.RETAKE, RefundReason.LATE_PAYMENT
    if order in {OrderStatus.PAID, OrderStatus.REFUNDED}:
        return Outcome.REFUND, RefundReason.PAID_TWICE
    return Outcome.REFUND, RefundReason.LATE_PAYMENT


def is_news(report: PaymentReport, *, known: PaymentStatus) -> bool:
    """Whether a report changes what is known: if it settles more. Callbacks are repeated and
    overtake each other, and this way they come to the same in whatever order they arrive."""
    return _SETTLES[report.status] > _SETTLES[known]
