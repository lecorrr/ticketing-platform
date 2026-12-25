"""The tables as the program sees them. The migrations own the schema, with every check, policy and
grant; tests/integration/test_schema.py compares the two."""

from ticketing.db.models.after_sale import (
    BaseBackup,
    FiscalReceipt,
    Letter,
    OffsiteCopy,
    OutboxMessage,
    Scan,
)
from ticketing.db.models.base import Base
from ticketing.db.models.events import Event, EventPlace, Hall, Zone
from ticketing.db.models.people import (
    AuditEntry,
    Organiser,
    RecoveryCode,
    RefreshToken,
    Staff,
    StaffSession,
)
from ticketing.db.models.sales import (
    LedgerEntry,
    LedgerTransaction,
    Order,
    OrderItem,
    Payment,
    ProviderEvent,
    Refund,
    Ticket,
)

__all__ = [
    "AuditEntry",
    "Base",
    "BaseBackup",
    "Event",
    "EventPlace",
    "FiscalReceipt",
    "Hall",
    "LedgerEntry",
    "LedgerTransaction",
    "Letter",
    "OffsiteCopy",
    "Order",
    "OrderItem",
    "Organiser",
    "OutboxMessage",
    "Payment",
    "ProviderEvent",
    "RecoveryCode",
    "RefreshToken",
    "Refund",
    "Scan",
    "Staff",
    "StaffSession",
    "Ticket",
    "Zone",
]
