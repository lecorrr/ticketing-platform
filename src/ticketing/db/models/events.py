from datetime import datetime
from typing import Any
from uuid import UUID

from sqlalchemy import (
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    PrimaryKeyConstraint,
    SmallInteger,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from ticketing.db.models.base import Base, Kopiykas
from ticketing.db.models.people import NEW_ID


class Hall(Base):
    __tablename__ = "halls"
    __table_args__ = (
        UniqueConstraint("organiser_id", "name", name="halls_one_per_name"),
        UniqueConstraint("id", "organiser_id", name="halls_id_organiser"),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, server_default=NEW_ID)
    organiser_id: Mapped[UUID] = mapped_column(ForeignKey("organisers.id"))
    name: Mapped[str]
    city: Mapped[str]
    address: Mapped[str]
    plan: Mapped[list[dict[str, Any]]] = mapped_column(JSONB)
    capacity: Mapped[int]
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())


class Event(Base):
    __tablename__ = "events"
    __table_args__ = (
        UniqueConstraint("id", "organiser_id", name="events_id_organiser"),
        ForeignKeyConstraint(["hall_id", "organiser_id"], ["halls.id", "halls.organiser_id"]),
        Index("events_of_organiser", "organiser_id", text("starts_at DESC"), text("id DESC")),
        Index("events_of_hall", "hall_id"),
        Index(
            "events_upcoming",
            "starts_at",
            "id",
            postgresql_where=text("status = 'published'"),
        ),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, server_default=NEW_ID)
    organiser_id: Mapped[UUID] = mapped_column(ForeignKey("organisers.id"))
    hall_id: Mapped[UUID]
    title: Mapped[str]
    description: Mapped[str] = mapped_column(server_default="")
    starts_at: Mapped[datetime]
    sale_opens_at: Mapped[datetime]
    sale_closes_at: Mapped[datetime]
    status: Mapped[str] = mapped_column(server_default="draft")
    waiting_room: Mapped[bool] = mapped_column(server_default=text("false"))
    shoppers: Mapped[int] = mapped_column(server_default=text("200"))
    max_places: Mapped[int] = mapped_column(server_default=text("6"))
    fee_bps: Mapped[int]
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())
    published_at: Mapped[datetime | None]
    cancelled_at: Mapped[datetime | None]


class Zone(Base):
    __tablename__ = "zones"
    __table_args__ = (
        UniqueConstraint("event_id", "name", name="zones_one_per_name"),
        UniqueConstraint("id", "event_id", name="zones_id_event"),
        ForeignKeyConstraint(
            ["event_id", "organiser_id"], ["events.id", "events.organiser_id"], ondelete="CASCADE"
        ),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, server_default=NEW_ID)
    organiser_id: Mapped[UUID]
    event_id: Mapped[UUID]
    position: Mapped[int] = mapped_column(SmallInteger)
    name: Mapped[str]
    price_kop: Mapped[int] = mapped_column(Kopiykas)


class EventPlace(Base):
    __tablename__ = "event_places"
    __table_args__ = (
        PrimaryKeyConstraint("event_id", "place"),
        ForeignKeyConstraint(
            ["event_id", "organiser_id"], ["events.id", "events.organiser_id"], ondelete="CASCADE"
        ),
        ForeignKeyConstraint(["zone_id", "event_id"], ["zones.id", "zones.event_id"]),
        Index(
            "event_places_free",
            "event_id",
            "zone_id",
            "place",
            postgresql_where=text("status = 'free'"),
        ),
        Index("event_places_of_zone", "zone_id"),
        Index("event_places_of_order", "order_id", postgresql_where=text("order_id IS NOT NULL")),
    )

    event_id: Mapped[UUID]
    place: Mapped[int]
    organiser_id: Mapped[UUID]
    zone_id: Mapped[UUID]
    kind: Mapped[str]
    section: Mapped[str]
    row_label: Mapped[str | None]
    seat_label: Mapped[str | None]
    x: Mapped[int]
    y: Mapped[int]
    status: Mapped[str] = mapped_column(server_default="free")
    order_id: Mapped[UUID | None] = mapped_column(
        ForeignKey("orders.id", name="event_places_order_id_fkey", use_alter=True)
    )
