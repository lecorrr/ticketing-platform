"""What the program expects of a payment provider, whichever it is, and of a fiscal registrar."""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Protocol
from uuid import UUID

from ticketing.core.fiscal import NewReceipt, ReceiptReport
from ticketing.core.payments import PayForm, PaymentReport, Provider, RefundStatus


@dataclass(frozen=True, slots=True)
class NewPayment:
    payment_id: UUID
    amount_kop: int
    description: str
    language: str
    # The buyer comes back here, and the provider reports here.
    return_url: str
    callback_url: str
    # After this the provider should not take the money any more.
    pay_until: datetime
    now: datetime


@dataclass(frozen=True, slots=True)
class Started:
    form: PayForm
    # Both None where a payment starts in the buyer's browser and the provider hears of it there.
    provider_ref: str | None = None
    page_url: str | None = None


@dataclass(frozen=True, slots=True)
class RefundRequest:
    refund_id: UUID
    payment_id: UUID
    provider_ref: str
    amount_kop: int


@dataclass(frozen=True, slots=True)
class Settled:
    """A line of the provider's own list of payments that went through."""

    payment_id: UUID | None
    provider_ref: str
    amount_kop: int
    refunded_kop: int


class PaymentProvider(Protocol):
    """Methods that reach the provider raise ProviderUnavailableError when nobody knows whether it
    did what it was asked, and ProviderRejectedError when it said no."""

    @property
    def name(self) -> Provider: ...

    async def start(self, payment: NewPayment) -> Started: ...

    async def report(self, payment_id: UUID, provider_ref: str | None) -> PaymentReport | None:
        """The payment as the provider sees it now; None if it has never heard of it."""
        ...

    async def refund(self, request: RefundRequest) -> RefundStatus: ...

    async def settled(self, since: datetime, until: datetime) -> Sequence[Settled]: ...

    async def signed_body(self, body: bytes, headers: Mapping[str, str]) -> str:
        """The part of a callback worth keeping, once its signature is checked. Raises
        AuthenticationError if the provider did not send it."""
        ...

    def read(self, signed_body: str) -> PaymentReport: ...


class FiscalRegistrar(Protocol):
    """Registers receipts with the tax service. Raises like a payment provider does."""

    async def register(self, receipt: NewReceipt) -> ReceiptReport: ...

    async def report(self, receipt_id: UUID) -> ReceiptReport | None:
        """The receipt as the registrar sees it now; None if it has never heard of it."""
        ...

    async def close_day(self) -> bool:
        """End the working day of the cash register. False if none was open."""
        ...
