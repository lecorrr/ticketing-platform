from datetime import datetime
from uuid import UUID

from sqlalchemy import (
    BigInteger,
    ForeignKey,
    ForeignKeyConstraint,
    Identity,
    Index,
    PrimaryKeyConstraint,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column

from ticketing.db.models.base import Base
from ticketing.db.models.people import NEW_ID


class FiscalReceipt(Base):
    __tablename__ = "fiscal_receipts"
    __table_args__ = (
        UniqueConstraint(
            "order_id",
            "kind",
            "refund_id",
            name="fiscal_receipts_once",
            postgresql_nulls_not_distinct=True,
        ),
        ForeignKeyConstraint(["order_id", "organiser_id"], ["orders.id", "orders.organiser_id"]),
        ForeignKeyConstraint(["refund_id", "organiser_id"], ["refunds.id", "refunds.organiser_id"]),
        Index(
            "fiscal_receipts_of_refund",
            "refund_id",
            postgresql_where=text("refund_id IS NOT NULL"),
        ),
        Index(
            "fiscal_receipts_due",
            "next_attempt_at",
            postgresql_where=text("next_attempt_at IS NOT NULL"),
        ),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, server_default=text("gen_random_uuid()"))
    organiser_id: Mapped[UUID]
    order_id: Mapped[UUID]
    kind: Mapped[str]
    refund_id: Mapped[UUID | None]
    status: Mapped[str] = mapped_column(server_default="requested")
    fiscal_code: Mapped[str | None]
    attempts: Mapped[int] = mapped_column(server_default=text("0"))
    next_attempt_at: Mapped[datetime | None]
    failure: Mapped[str | None]
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())
    done_at: Mapped[datetime | None]


class Letter(Base):
    __tablename__ = "letters"
    __table_args__ = (
        UniqueConstraint("kind", "about_id", name="letters_once"),
        Index("letters_of_organiser", "organiser_id"),
        Index(
            "letters_due",
            "next_attempt_at",
            postgresql_where=text("next_attempt_at IS NOT NULL"),
        ),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, server_default=NEW_ID)
    organiser_id: Mapped[UUID] = mapped_column(ForeignKey("organisers.id"))
    kind: Mapped[str]
    about_id: Mapped[UUID]
    status: Mapped[str] = mapped_column(server_default="waiting")
    attempts: Mapped[int] = mapped_column(server_default=text("0"))
    next_attempt_at: Mapped[datetime | None]
    failure: Mapped[str | None]
    asked_at: Mapped[datetime] = mapped_column(server_default=func.now())
    sent_at: Mapped[datetime | None]


class Scan(Base):
    __tablename__ = "scans"
    __table_args__ = (
        ForeignKeyConstraint(["event_id", "organiser_id"], ["events.id", "events.organiser_id"]),
        ForeignKeyConstraint(["ticket_id", "organiser_id"], ["tickets.id", "tickets.organiser_id"]),
        ForeignKeyConstraint(["staff_id", "organiser_id"], ["staff.id", "staff.organiser_id"]),
        Index("scans_of_event", "event_id", text("scanned_at DESC")),
        Index("scans_of_ticket", "ticket_id", postgresql_where=text("ticket_id IS NOT NULL")),
        Index("scans_of_staff", "staff_id"),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True)
    organiser_id: Mapped[UUID]
    event_id: Mapped[UUID]
    ticket_id: Mapped[UUID | None]
    staff_id: Mapped[UUID]
    outcome: Mapped[str]
    scanned_at: Mapped[datetime]
    recorded_at: Mapped[datetime] = mapped_column(server_default=func.now())
    offline: Mapped[bool] = mapped_column(server_default=text("false"))


class OutboxMessage(Base):
    __tablename__ = "outbox"
    __table_args__ = (
        PrimaryKeyConstraint("at", "id"),
        Index("outbox_waiting", "at", "id", postgresql_where=text("published_at IS NULL")),
        {"postgresql_partition_by": "RANGE (at)"},
    )

    id: Mapped[int] = mapped_column(BigInteger, Identity(always=True))
    at: Mapped[datetime] = mapped_column(server_default=func.now())
    topic: Mapped[str]
    organiser_id: Mapped[UUID | None]
    object_id: Mapped[UUID | None]
    trace_parent: Mapped[str | None]
    claimed_until: Mapped[datetime | None]
    published_at: Mapped[datetime | None]


class BaseBackup(Base):
    __tablename__ = "base_backups"

    finished_at: Mapped[datetime] = mapped_column(primary_key=True, server_default=func.now())
    label: Mapped[str]
    size_bytes: Mapped[int] = mapped_column(BigInteger)


class OffsiteCopy(Base):
    """One row at most. scripts/backup.sh writes it."""

    __tablename__ = "offsite_copy"

    only_row: Mapped[bool] = mapped_column(primary_key=True, server_default=text("true"))
    sent_at: Mapped[datetime]
