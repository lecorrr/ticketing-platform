"""What a fiscal receipt says."""

from collections import Counter
from collections.abc import Iterable
from dataclasses import dataclass
from enum import StrEnum
from uuid import UUID

_LONGEST_NAME = 120


class ReceiptStatus(StrEnum):
    REQUESTED = "requested"
    SENT = "sent"  # the registrar has been asked, and its answer may have been lost
    DONE = "done"
    FAILED = "failed"


@dataclass(frozen=True, slots=True)
class Goods:
    code: str
    name: str
    price_kop: int
    quantity: int


@dataclass(frozen=True, slots=True)
class NewReceipt:
    receipt_id: UUID
    goods: tuple[Goods, ...]
    # Where the registrar sends the receipt; handing one to the buyer is the law.
    email: str
    # The receipt of the sale, for a receipt that takes goods back.
    returns: UUID | None = None

    @property
    def total_kop(self) -> int:
        return sum(item.price_kop * item.quantity for item in self.goods)


@dataclass(frozen=True, slots=True)
class ReceiptReport:
    status: ReceiptStatus
    fiscal_code: str | None = None
    failure: str | None = None


def goods_of(title: str, tickets: Iterable[tuple[str, int, int]]) -> tuple[Goods, ...]:
    """Lines for tickets given as (zone, price, fee). Equal tickets share a line, and the service
    fee has lines of its own: it is another service, sold by somebody else."""
    prices: Counter[tuple[str, int]] = Counter()
    fees: Counter[int] = Counter()
    for zone, price_kop, fee_kop in tickets:
        prices[zone, price_kop] += 1
        if fee_kop:
            fees[fee_kop] += 1
    # A receipt is a document for the state, so it is in Ukrainian whatever the buyer reads.
    return (
        *(
            Goods(f"ticket-{price}", f"Квиток, {zone}, {title}"[:_LONGEST_NAME], price, count)
            for (zone, price), count in sorted(prices.items())
        ),
        *(Goods(f"fee-{fee}", "Сервісний збір", fee, count) for fee, count in sorted(fees.items())),
    )
