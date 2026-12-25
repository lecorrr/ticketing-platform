from datetime import datetime
from uuid import UUID

from sqlalchemy import (
    ARRAY,
    BigInteger,
    Computed,
    ForeignKeyConstraint,
    Identity,
    Index,
    Integer,
    PrimaryKeyConstraint,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column

from ticketing.db.models.base import Base, Kopiykas
from ticketing.db.models.people import NEW_ID


class Order(Base):
    __tablename__ = "orders"
    __table_args__ = (
        UniqueConstraint("number", name="orders_one_per_number"),
        UniqueConstraint("id", "organiser_id", name="orders_id_organiser"),
        UniqueConstraint("event_id", "idempotency_key", name="orders_one_per_idempotency_key"),
        ForeignKeyConstraint(["event_id", "organiser_id"], ["events.id", "events.organiser_id"]),
        Index(
            "orders_due_to_expire",
            "hold_expires_at",
            postgresql_where=text("hold_expires_at IS NOT NULL"),
        ),
        Index("orders_of_event", "event_id", text("id DESC")),
        Index("orders_of_buyer", "event_id", "email"),
        Index("orders_of_buyer_everywhere", "organiser_id", "email", text("id DESC")),
        Index(
            "orders_one_live_per_pass",
            "pass_id",
            unique=True,
            postgresql_where=text(
                "pass_id IS NOT NULL AND status IN ('reserved', 'awaiting_payment', 'paid')"
            ),
        ),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, server_default=NEW_ID)
    organiser_id: Mapped[UUID]
    event_id: Mapped[UUID]
    number: Mapped[str]
    status: Mapped[str] = mapped_column(server_default="reserved")
    email: Mapped[str]
    buyer_name: Mapped[str]
    language: Mapped[str]
    tickets_kop: Mapped[int] = mapped_column(Kopiykas)
    fee_kop: Mapped[int] = mapped_column(Kopiykas)
    hold_expires_at: Mapped[datetime | None]
    idempotency_key: Mapped[UUID]
    request_hash: Mapped[bytes]
    pass_id: Mapped[UUID | None]
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())
    paid_at: Mapped[datetime | None]

    @property
    def total_kop(self) -> int:
        return self.tickets_kop + self.fee_kop


class OrderItem(Base):
    __tablename__ = "order_items"
    __table_args__ = (
        PrimaryKeyConstraint("order_id", "place"),
        ForeignKeyConstraint(
            ["order_id", "organiser_id"], ["orders.id", "orders.organiser_id"], ondelete="CASCADE"
        ),
        ForeignKeyConstraint(
            ["event_id", "place"], ["event_places.event_id", "event_places.place"]
        ),
        Index("order_items_of_place", "event_id", "place"),
    )

    order_id: Mapped[UUID]
    event_id: Mapped[UUID]
    place: Mapped[int]
    organiser_id: Mapped[UUID]
    price_kop: Mapped[int] = mapped_column(Kopiykas)
    fee_kop: Mapped[int] = mapped_column(Kopiykas)


class Ticket(Base):
    __tablename__ = "tickets"
    __table_args__ = (
        UniqueConstraint("id", "organiser_id", name="tickets_id_organiser"),
        ForeignKeyConstraint(["order_id", "organiser_id"], ["orders.id", "orders.organiser_id"]),
        ForeignKeyConstraint(["order_id", "place"], ["order_items.order_id", "order_items.place"]),
        Index(
            "tickets_one_per_place",
            "event_id",
            "place",
            unique=True,
            postgresql_where=text("status <> 'void'"),
        ),
        Index("tickets_of_order", "order_id", "place"),
        Index(
            "tickets_not_welcome",
            "event_id",
            "id",
            postgresql_include=["status"],
            postgresql_where=text("status <> 'valid'"),
        ),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, server_default=NEW_ID)
    organiser_id: Mapped[UUID]
    event_id: Mapped[UUID]
    order_id: Mapped[UUID]
    place: Mapped[int]
    status: Mapped[str] = mapped_column(server_default="valid")
    issued_at: Mapped[datetime] = mapped_column(server_default=func.now())
    used_at: Mapped[datetime | None]
    voided_at: Mapped[datetime | None]


class Payment(Base):
    __tablename__ = "payments"
    __table_args__ = (
        UniqueConstraint("id", "organiser_id", name="payments_id_organiser"),
        ForeignKeyConstraint(["order_id", "organiser_id"], ["orders.id", "orders.organiser_id"]),
        Index(
            "payments_one_per_provider_ref",
            "provider",
            "provider_ref",
            unique=True,
            postgresql_where=text("provider_ref IS NOT NULL"),
        ),
        Index(
            "payments_one_open_per_provider",
            "order_id",
            "provider",
            unique=True,
            postgresql_where=text("status IN ('created', 'pending')"),
        ),
        Index("payments_of_order", "order_id"),
        Index(
            "payments_due_for_check",
            "next_check_at",
            postgresql_where=text("next_check_at IS NOT NULL"),
        ),
        Index(
            "payments_by_success",
            "succeeded_at",
            postgresql_where=text("succeeded_at IS NOT NULL"),
        ),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, server_default=NEW_ID)
    organiser_id: Mapped[UUID]
    order_id: Mapped[UUID]
    provider: Mapped[str]
    status: Mapped[str] = mapped_column(server_default="created")
    amount_kop: Mapped[int] = mapped_column(Kopiykas)
    provider_ref: Mapped[str | None]
    page_url: Mapped[str | None]
    failure: Mapped[str | None]
    refund_kop: Mapped[int] = mapped_column(Kopiykas, server_default=text("0"))
    next_check_at: Mapped[datetime | None]
    checks: Mapped[int] = mapped_column(server_default=text("0"))
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())
    succeeded_at: Mapped[datetime | None]


class Refund(Base):
    __tablename__ = "refunds"
    __table_args__ = (
        UniqueConstraint("id", "organiser_id", name="refunds_id_organiser"),
        UniqueConstraint("order_id", "idempotency_key", name="refunds_one_per_idempotency_key"),
        ForeignKeyConstraint(
            ["payment_id", "organiser_id"], ["payments.id", "payments.organiser_id"]
        ),
        ForeignKeyConstraint(["order_id", "organiser_id"], ["orders.id", "orders.organiser_id"]),
        Index("refunds_of_payment", "payment_id"),
        Index(
            "refunds_due",
            "next_attempt_at",
            postgresql_where=text("next_attempt_at IS NOT NULL"),
        ),
        Index(
            "refunds_one_in_flight_per_payment",
            "payment_id",
            unique=True,
            postgresql_where=text("status = 'sent'"),
        ),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, server_default=NEW_ID)
    organiser_id: Mapped[UUID]
    payment_id: Mapped[UUID]
    order_id: Mapped[UUID]
    status: Mapped[str] = mapped_column(server_default="requested")
    reason: Mapped[str]
    places: Mapped[list[int]] = mapped_column(ARRAY(Integer), server_default=text("'{}'"))
    tickets_kop: Mapped[int] = mapped_column(Kopiykas)
    fee_kop: Mapped[int] = mapped_column(Kopiykas)
    # Written by the database, so it is there as soon as the row is.
    amount_kop: Mapped[int | None] = mapped_column(
        Kopiykas, Computed("tickets_kop + fee_kop", persisted=True)
    )
    requested_by: Mapped[UUID | None]
    idempotency_key: Mapped[UUID | None]
    attempts: Mapped[int] = mapped_column(server_default=text("0"))
    next_attempt_at: Mapped[datetime | None]
    failure: Mapped[str | None]
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())
    succeeded_at: Mapped[datetime | None]


class ProviderEvent(Base):
    __tablename__ = "provider_events"
    __table_args__ = (
        UniqueConstraint("provider", "body_hash", name="provider_events_once"),
        Index("provider_events_waiting", "id", postgresql_where=text("handled_at IS NULL")),
    )

    id: Mapped[int] = mapped_column(BigInteger, Identity(always=True), primary_key=True)
    provider: Mapped[str]
    body: Mapped[str]
    body_hash: Mapped[bytes]
    received_at: Mapped[datetime] = mapped_column(server_default=func.now())
    handled_at: Mapped[datetime | None]


class LedgerTransaction(Base):
    __tablename__ = "ledger_transactions"
    __table_args__ = (
        UniqueConstraint("id", "organiser_id", name="ledger_transactions_id_organiser"),
        UniqueConstraint(
            "kind",
            "payment_id",
            "refund_id",
            name="ledger_transactions_once",
            postgresql_nulls_not_distinct=True,
        ),
        ForeignKeyConstraint(["event_id", "organiser_id"], ["events.id", "events.organiser_id"]),
        ForeignKeyConstraint(
            ["payment_id", "organiser_id"], ["payments.id", "payments.organiser_id"]
        ),
        ForeignKeyConstraint(["refund_id", "organiser_id"], ["refunds.id", "refunds.organiser_id"]),
        Index("ledger_transactions_of_event", "organiser_id", "event_id"),
        Index("ledger_transactions_of_payment", "payment_id"),
        Index(
            "ledger_transactions_of_refund",
            "refund_id",
            postgresql_where=text("refund_id IS NOT NULL"),
        ),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, server_default=NEW_ID)
    organiser_id: Mapped[UUID]
    event_id: Mapped[UUID]
    kind: Mapped[str]
    payment_id: Mapped[UUID]
    refund_id: Mapped[UUID | None]
    booked_at: Mapped[datetime] = mapped_column(server_default=func.now())


class LedgerEntry(Base):
    __tablename__ = "ledger_entries"
    __table_args__ = (
        PrimaryKeyConstraint("transaction_id", "account"),
        ForeignKeyConstraint(
            ["transaction_id", "organiser_id"],
            ["ledger_transactions.id", "ledger_transactions.organiser_id"],
        ),
    )

    transaction_id: Mapped[UUID]
    account: Mapped[str]
    organiser_id: Mapped[UUID]
    amount_kop: Mapped[int] = mapped_column(Kopiykas)
