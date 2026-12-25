"""What an order can go through, and who may do what."""

from itertools import product
from uuid import uuid4

import pytest

from ticketing.core.access import FRESH_SECOND_FACTOR, Permission, Principal, Role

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
