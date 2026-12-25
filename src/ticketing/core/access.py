"""Who may do what. A route names a permission; a role is a set of them."""

from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum
from uuid import UUID


class Permission(StrEnum):
    EVENTS_READ = "events:read"
    EVENTS_WRITE = "events:write"
    EVENTS_CANCEL = "events:cancel"
    ORDERS_READ = "orders:read"
    ORDERS_REFUND = "orders:refund"
    REPORTS_READ = "reports:read"
    DOOR_SCAN = "door:scan"
    STAFF_MANAGE = "staff:manage"
    AUDIT_READ = "audit:read"


class Role(StrEnum):
    OWNER = "owner"
    MANAGER = "manager"
    FINANCE = "finance"
    DOOR = "door"


ROLE_PERMISSIONS: dict[Role, frozenset[Permission]] = {
    Role.OWNER: frozenset(Permission),
    Role.MANAGER: frozenset(
        {
            Permission.EVENTS_READ,
            Permission.EVENTS_WRITE,
            Permission.ORDERS_READ,
            Permission.DOOR_SCAN,
        }
    ),
    Role.FINANCE: frozenset(
        {
            Permission.EVENTS_READ,
            Permission.ORDERS_READ,
            Permission.ORDERS_REFUND,
            Permission.REPORTS_READ,
        }
    ),
    # A phone at the entrance is lost or lent more easily than an office computer.
    Role.DOOR: frozenset({Permission.DOOR_SCAN}),
}

# These move money, cannot be undone or give someone else access, so a stolen session is not
# enough: the second factor has to have been given a moment ago.
FRESH_SECOND_FACTOR = frozenset(
    {Permission.EVENTS_CANCEL, Permission.ORDERS_REFUND, Permission.STAFF_MANAGE}
)


@dataclass(frozen=True, slots=True)
class Principal:
    """A signed-in member of an organiser's staff."""

    staff_id: UUID
    organiser_id: UUID
    session_id: UUID
    role: Role
    # Until when the last one-time code counts. A token can live longer than that.
    fresh_until: datetime | None

    def may(self, permission: Permission) -> bool:
        return permission in ROLE_PERMISSIONS[self.role]

    def second_factor_fresh(self, now: datetime) -> bool:
        return self.fresh_until is not None and now < self.fresh_until
