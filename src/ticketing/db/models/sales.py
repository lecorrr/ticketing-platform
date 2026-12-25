from datetime import datetime
from uuid import UUID

from sqlalchemy import (
    ForeignKeyConstraint,
    Index,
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
