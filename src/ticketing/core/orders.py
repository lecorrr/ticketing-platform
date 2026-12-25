"""What an order can go through."""

from enum import StrEnum

from ticketing.core.errors import ConflictError


class OrderStatus(StrEnum):
    RESERVED = "reserved"  # places are held, nobody has started to pay
    AWAITING_PAYMENT = "awaiting_payment"  # the buyer has been sent to a provider
    PAID = "paid"
    EXPIRED = "expired"  # the hold ran out and the places are free again
    CANCELLED = "cancelled"  # the buyer let the places go
    REFUNDED = "refunded"  # every ticket has been refunded


HOLDING = frozenset({OrderStatus.RESERVED, OrderStatus.AWAITING_PAYMENT})

# Expired to paid is not a mistake. The money can arrive after the hold ran out, and if the places
# are still free the buyer gets them.
_NEXT: dict[OrderStatus, frozenset[OrderStatus]] = {
    OrderStatus.RESERVED: frozenset(
        {OrderStatus.AWAITING_PAYMENT, OrderStatus.EXPIRED, OrderStatus.CANCELLED}
    ),
    OrderStatus.AWAITING_PAYMENT: frozenset(
        {
            OrderStatus.AWAITING_PAYMENT,
            OrderStatus.PAID,
            OrderStatus.EXPIRED,
            OrderStatus.CANCELLED,
        }
    ),
    OrderStatus.EXPIRED: frozenset({OrderStatus.PAID}),
    OrderStatus.PAID: frozenset({OrderStatus.REFUNDED}),
    OrderStatus.CANCELLED: frozenset(),
    OrderStatus.REFUNDED: frozenset(),
}


def may_become(current: OrderStatus, wanted: OrderStatus) -> bool:
    return wanted in _NEXT[current]


def become(current: OrderStatus, wanted: OrderStatus) -> OrderStatus:
    if not may_become(current, wanted):
        raise ConflictError(f"an order that is {current} cannot become {wanted}")
    return wanted
