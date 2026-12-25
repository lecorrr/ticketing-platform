"""What follows from what a provider says, and that the books always balance."""

from collections import Counter
from itertools import permutations
from uuid import UUID

import pytest
from hypothesis import given
from hypothesis import strategies as st

from ticketing.core import ledger
from ticketing.core.errors import ConflictError
from ticketing.core.orders import OrderStatus, become, may_become
from ticketing.core.payments import (
    Outcome,
    PaymentReport,
    PaymentStatus,
    Provider,
    RefundReason,
    is_news,
    on_money,
)

ID = UUID("01a2a5f8-c9e9-7b40-9c32-c349e47d3ef0")
said = st.sampled_from([status for status in PaymentStatus if status is not PaymentStatus.CREATED])


def report(status: PaymentStatus) -> PaymentReport:
    return PaymentReport(Provider.LIQPAY, ID, "ref", status, 100)


def after(statuses: tuple[PaymentStatus, ...]) -> PaymentStatus:
    known = PaymentStatus.CREATED
    for status in statuses:
        if is_news(report(status), known=known):
            known = status
    return known


@given(st.lists(said, min_size=1, max_size=5))
def test_callbacks_mean_the_same_in_whatever_order_they_arrive(
    statuses: list[PaymentStatus],
) -> None:
    ends = {after(order) for order in permutations(statuses)}
    assert len(ends) == 1
    if PaymentStatus.SUCCEEDED in statuses:
        assert ends == {PaymentStatus.SUCCEEDED}


def test_a_declined_card_is_not_the_end() -> None:
    declined, paid, open_ = PaymentStatus.FAILED, PaymentStatus.SUCCEEDED, PaymentStatus.PENDING
    assert after((open_, declined, open_)) is declined
    assert after((open_, declined, open_, paid)) is paid
    assert after((paid, declined)) is paid


@given(st.sampled_from(PaymentStatus))
def test_the_same_callback_twice_is_no_news(status: PaymentStatus) -> None:
    assert not is_news(report(status), known=status)


SETTLE, RETAKE, REFUND = Outcome.SETTLE, Outcome.RETAKE, Outcome.REFUND


@pytest.mark.parametrize(
    ("order", "outcome", "reason"),
    [
        (OrderStatus.RESERVED, SETTLE, None),
        (OrderStatus.AWAITING_PAYMENT, SETTLE, None),
        (OrderStatus.EXPIRED, RETAKE, RefundReason.LATE_PAYMENT),
        (OrderStatus.PAID, REFUND, RefundReason.PAID_TWICE),
        (OrderStatus.REFUNDED, REFUND, RefundReason.PAID_TWICE),
        (OrderStatus.CANCELLED, REFUND, RefundReason.LATE_PAYMENT),
    ],
)
def test_money_gets_tickets_or_goes_back(
    order: OrderStatus, outcome: Outcome, reason: RefundReason | None
) -> None:
    decided = on_money(order, expected_kop=100, received_kop=100, event_on=True)
    assert decided == (outcome, reason)


@pytest.mark.parametrize("order", OrderStatus)
def test_the_wrong_amount_or_a_cancelled_event_never_gets_tickets(order: OrderStatus) -> None:
    for received in (99, 101):
        wrong = on_money(order, expected_kop=100, received_kop=received, event_on=True)
        assert wrong == (REFUND, RefundReason.WRONG_AMOUNT)
    off = on_money(order, expected_kop=100, received_kop=100, event_on=False)
    assert off == (REFUND, RefundReason.EVENT_CANCELLED)


def test_an_order_goes_only_forward() -> None:
    allowed = {
        (now.value, then.value)
        for now in OrderStatus
        for then in OrderStatus
        if may_become(now, then)
    }
    assert allowed == {
        ("reserved", "awaiting_payment"),
        ("reserved", "expired"),
        ("reserved", "cancelled"),
        ("awaiting_payment", "awaiting_payment"),
        ("awaiting_payment", "paid"),
        ("awaiting_payment", "expired"),
        ("awaiting_payment", "cancelled"),
        ("expired", "paid"),
        ("paid", "refunded"),
    }
    with pytest.raises(ConflictError, match="an order that is refunded cannot become paid"):
        become(OrderStatus.REFUNDED, OrderStatus.PAID)


kop = st.integers(0, 10**9)


def balances(*transactions: tuple[ledger.Entry, ...]) -> Counter[ledger.Account]:
    total: Counter[ledger.Account] = Counter()
    for entries in transactions:
        for entry in entries:
            total[entry.account] += entry.amount_kop
    return total


@given(st.sampled_from(Provider), kop, kop)
def test_every_booking_adds_up_to_zero(provider: Provider, tickets: int, fee: int) -> None:
    for entries in (
        ledger.sale(provider, tickets_kop=tickets, fee_kop=fee),
        ledger.refund(provider, tickets_kop=tickets, fee_kop=fee),
        ledger.unmatched(provider, tickets),
        ledger.unmatched_refund(provider, tickets),
    ):
        assert sum(entry.amount_kop for entry in entries) == 0
        assert all(entry.amount_kop for entry in entries)


@given(st.sampled_from(Provider), kop, kop)
def test_what_is_given_back_leaves_nothing_behind(
    provider: Provider, tickets: int, fee: int
) -> None:
    sold = ledger.sale(provider, tickets_kop=tickets, fee_kop=fee)
    returned = ledger.refund(provider, tickets_kop=tickets, fee_kop=fee)
    assert not any(balances(sold, returned).values())
    arrived = ledger.unmatched(provider, tickets)
    sent_back = ledger.unmatched_refund(provider, tickets)
    assert not any(balances(arrived, sent_back).values())


def test_a_sale_is_owed_to_the_organiser_and_the_fee_is_ours() -> None:
    assert balances(ledger.sale(Provider.MONOBANK, tickets_kop=50000, fee_kop=2500)) == {
        ledger.Account.MONOBANK: 52500,
        ledger.Account.ORGANISER: -50000,
        ledger.Account.FEES: -2500,
    }
