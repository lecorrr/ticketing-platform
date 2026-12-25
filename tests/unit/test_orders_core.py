"""What an order can go through, and who may do what."""

from itertools import product
from uuid import uuid4

import pytest

from ticketing.core.access import FRESH_SECOND_FACTOR, Permission, Principal, Role
from ticketing.core.errors import ConflictError
from ticketing.core.orders import OrderStatus, become

STEPS = {
    ("reserved", "awaiting_payment"),
    ("reserved", "expired"),
    ("reserved", "cancelled"),
    ("awaiting_payment", "awaiting_payment"),  # with the other provider
    ("awaiting_payment", "paid"),
    ("awaiting_payment", "expired"),
    ("awaiting_payment", "cancelled"),
    ("expired", "paid"),  # the money came late, and the places are still free
    ("paid", "refunded"),
}


@pytest.mark.parametrize(("current", "wanted"), [*product(OrderStatus, OrderStatus)])
def test_an_order_takes_these_steps_and_no_others(
    current: OrderStatus, wanted: OrderStatus
) -> None:
    if (current, wanted) in STEPS:
        assert become(current, wanted) is wanted
    else:
        with pytest.raises(ConflictError, match=f"{current} cannot become {wanted}"):
            become(current, wanted)


MAY = {
    Role.OWNER: set(Permission),
    Role.MANAGER: {
        Permission.EVENTS_READ,
        Permission.EVENTS_WRITE,
        Permission.ORDERS_READ,
        Permission.DOOR_SCAN,
    },
    Role.FINANCE: {
        Permission.EVENTS_READ,
        Permission.ORDERS_READ,
        Permission.ORDERS_REFUND,
        Permission.REPORTS_READ,
    },
    Role.DOOR: {Permission.DOOR_SCAN},
}


@pytest.mark.parametrize(("role", "permission"), [*product(Role, Permission)])
def test_who_may_do_what(role: Role, permission: Permission) -> None:
    somebody = Principal(uuid4(), uuid4(), uuid4(), role, fresh_until=None)
    assert somebody.may(permission) == (permission in MAY[role])


def test_what_cannot_be_undone_needs_a_fresh_second_factor() -> None:
    assert {
        Permission.EVENTS_CANCEL,
        Permission.ORDERS_REFUND,
        Permission.STAFF_MANAGE,
    } == FRESH_SECOND_FACTOR
