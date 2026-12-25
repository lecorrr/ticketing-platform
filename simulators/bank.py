"""The money itself. Both payment providers keep theirs here, so a drill can ask how much was
taken and given back and compare that with the program's ledger."""

import itertools
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Literal

import httpx
from pydantic import TypeAdapter

from simulators.faults import Trouble

Status = Literal["created", "processing", "success", "failure", "expired"]
_RETRIES = 3


@dataclass
class Refund:
    amount_kop: int
    at: datetime
    # What the shop calls it, where the provider lets it.
    reference: str | None = None
    done: bool = True


@dataclass
class Payment:
    provider: str
    # The provider's number and the shop's.
    ref: str
    reference: str
    amount_kop: int
    callback_url: str
    return_url: str
    description: str
    until: datetime
    status: Status = "created"
    created_at: datetime = field(default_factory=lambda: datetime.now(tz=UTC))
    changed_at: datetime = field(default_factory=lambda: datetime.now(tz=UTC))
    refunds: list[Refund] = field(default_factory=list)

    @property
    def refunded_kop(self) -> int:
        return sum(refund.amount_kop for refund in self.refunds if refund.done)

    @property
    def promised_kop(self) -> int:
        return sum(refund.amount_kop for refund in self.refunds)


_PAYMENTS = TypeAdapter(list[Payment])


@dataclass
class Counted:
    sent: int = 0
    lost: int = 0
    repeated: int = 0
    given_up: int = 0


class Bank:
    def __init__(
        self,
        trouble: Trouble,
        client: httpx.AsyncClient,
        *,
        retry_after_s: float,
        sleep: Callable[[float], Awaitable[None]],
    ) -> None:
        self.trouble = trouble
        self.payments: dict[tuple[str, str], Payment] = {}
        self.callbacks = Counted()
        self._client = client
        self._retry_after_s = retry_after_s
        self._sleep = sleep
        self._numbers = itertools.count(int(time.time()) * 1000)

    def recall(self, file: Path) -> None:
        """A real bank remembers what was paid before it was restarted."""
        if file.exists():
            for payment in _PAYMENTS.validate_json(file.read_bytes()):
                self.add(payment)

    def write_down(self, file: Path) -> None:
        file.write_bytes(_PAYMENTS.dump_json(list(self.payments.values())))

    def new_ref(self) -> int:
        return next(self._numbers)

    def add(self, payment: Payment) -> Payment:
        self.payments[payment.provider, payment.ref] = payment
        return payment

    def by_reference(self, provider: str, reference: str) -> Payment | None:
        return next(
            (
                payment
                for payment in reversed(self.payments.values())
                if payment.provider == provider and payment.reference == reference
            ),
            None,
        )

    def change(self, payment: Payment, status: Status) -> None:
        payment.status = status
        # Never the same moment twice: whoever reads it orders the changes by it.
        payment.changed_at = max(
            datetime.now(tz=UTC), payment.changed_at + timedelta(microseconds=1)
        )

    def take(self, payment: Payment) -> bool:
        """The buyer presses "pay". False if the card is declined."""
        paid = not self.trouble.happens(self.trouble.faults.declined)
        self.change(payment, "success" if paid else "failure")
        return paid

    def give_back(self, payment: Payment, amount_kop: int, reference: str | None) -> Refund | None:
        """None if there is not that much left of it."""
        if payment.status != "success" or payment.promised_kop + amount_kop > payment.amount_kop:
            return None
        slow = self.trouble.happens(self.trouble.faults.slow_refunds)
        refund = Refund(amount_kop, datetime.now(tz=UTC), reference, done=not slow)
        payment.refunds.append(refund)
        payment.changed_at = refund.at
        return refund

    def finish_refunds(self, payment: Payment) -> None:
        for refund in payment.refunds:
            refund.done = True

    async def call_back(self, url: str, content: bytes, headers: dict[str, str]) -> None:
        """Send a callback the way providers do: again after a wait until somebody says 200."""
        faults = self.trouble.faults
        if self.trouble.happens(faults.lost_callbacks):
            self.callbacks.lost += 1
            return
        times = 2 if self.trouble.happens(faults.repeated_callbacks) else 1
        self.callbacks.repeated += times - 1
        for _ in range(times):
            await self.trouble.wait_before_callback()
            await self._deliver(url, content, headers)

    async def _deliver(self, url: str, content: bytes, headers: dict[str, str]) -> None:
        for attempt in range(_RETRIES):
            if attempt:
                await self._sleep(self._retry_after_s * attempt)
            try:
                answer = await self._client.post(url, content=content, headers=headers, timeout=5)
            except httpx.HTTPError:
                continue
            if answer.status_code == httpx.codes.OK:
                self.callbacks.sent += 1
                return
        self.callbacks.given_up += 1
