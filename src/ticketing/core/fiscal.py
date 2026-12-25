"""What a fiscal receipt says."""

from dataclasses import dataclass
from enum import StrEnum
from uuid import UUID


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
