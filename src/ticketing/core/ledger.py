"""Double-entry bookkeeping. Money never appears or disappears; it moves between accounts.

Amounts are signed: what a provider holds for us is positive, what we owe is negative. The entries
of one transaction add up to zero, and the database refuses a transaction where they do not.
"""

from dataclasses import dataclass
from enum import StrEnum

from ticketing.core.payments import Provider


class Account(StrEnum):
    LIQPAY = "provider:liqpay"
    MONOBANK = "provider:monobank"
    ORGANISER = "organiser"  # owed to the organiser for tickets
    FEES = "fees"  # the platform's income
    BUYERS = "buyers"  # money that arrived and has to go back


class Booking(StrEnum):
    SALE = "sale"
    REFUND = "refund"
    UNMATCHED = "unmatched"
    UNMATCHED_REFUND = "unmatched_refund"


@dataclass(frozen=True, slots=True)
class Entry:
    account: Account
    amount_kop: int


def _of(provider: Provider) -> Account:
    return Account(f"provider:{provider}")


def _without_zeros(*entries: Entry) -> tuple[Entry, ...]:
    return tuple(entry for entry in entries if entry.amount_kop)


def sale(provider: Provider, *, tickets_kop: int, fee_kop: int) -> tuple[Entry, ...]:
    return _without_zeros(
        Entry(_of(provider), tickets_kop + fee_kop),
        Entry(Account.ORGANISER, -tickets_kop),
        Entry(Account.FEES, -fee_kop),
    )


def refund(provider: Provider, *, tickets_kop: int, fee_kop: int) -> tuple[Entry, ...]:
    return tuple(
        Entry(entry.account, -entry.amount_kop)
        for entry in sale(provider, tickets_kop=tickets_kop, fee_kop=fee_kop)
    )


def unmatched(provider: Provider, amount_kop: int) -> tuple[Entry, ...]:
    """Money for an order that cannot have its places any more."""
    return _without_zeros(Entry(_of(provider), amount_kop), Entry(Account.BUYERS, -amount_kop))


def unmatched_refund(provider: Provider, amount_kop: int) -> tuple[Entry, ...]:
    return _without_zeros(Entry(_of(provider), -amount_kop), Entry(Account.BUYERS, amount_kop))
