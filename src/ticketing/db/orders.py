"""Statements about orders and their tickets.

Everything that changes an order locks its row first, then its payment, then its places. One order
of locking everywhere is what keeps the expiry of a hold, a late payment and a refund that happen
in the same second from blocking each other for good.
"""

from collections.abc import Collection, Sequence
from dataclasses import dataclass
from datetime import datetime
from uuid import UUID

from sqlalchemy import ColumnElement, func, insert, select, text, update
from sqlalchemy.ext.asyncio import AsyncSession

from ticketing.db.models import (
    Event,
    EventPlace,
    Hall,
    Order,
    OrderItem,
    Payment,
    Ticket,
    Zone,
)


@dataclass(frozen=True, slots=True)
class Line:
    """One place of an order, as it is shown."""

    place: int
    zone: str
    section: str
    row: str | None
    seat: str | None
    price_kop: int
    fee_kop: int
    ticket_id: UUID | None
    ticket_status: str | None


async def organiser_of_order(session: AsyncSession, order_id: UUID) -> UUID | None:
    found: UUID | None = await session.scalar(
        text("SELECT lookup.organiser_of_order(:order)"), {"order": order_id}
    )
    return found


async def due_to_expire(session: AsyncSession, *, how_many: int) -> list[tuple[UUID, UUID]]:
    rows = await session.execute(
        text("SELECT organiser_id, id FROM lookup.orders_due_to_expire(:n)"), {"n": how_many}
    )
    return [(row.organiser_id, row.id) for row in rows]


async def find(session: AsyncSession, order_id: UUID, *, lock: bool = False) -> Order | None:
    return await session.get(Order, order_id, with_for_update=lock)


async def with_event(session: AsyncSession, order_id: UUID) -> tuple[Order, Event, Hall] | None:
    rows = await session.execute(
        select(Order, Event, Hall)
        .join(Event, Event.id == Order.event_id)
        .join(Hall, Hall.id == Event.hall_id)
        .where(Order.id == order_id)
    )
    row = rows.one_or_none()
    return (row[0], row[1], row[2]) if row else None


async def by_idempotency_key(session: AsyncSession, event_id: UUID, key: UUID) -> Order | None:
    return await session.scalar(
        select(Order).where(Order.event_id == event_id, Order.idempotency_key == key)
    )


async def places_of_buyer(session: AsyncSession, event_id: UUID, email: str) -> int:
    """How many places this buyer holds or has bought."""
    count = await session.scalar(
        select(func.count())
        .select_from(EventPlace)
        .join(Order, Order.id == EventPlace.order_id)
        .where(Order.event_id == event_id, Order.email == email)
    )
    return count or 0


async def add_items(session: AsyncSession, items: Sequence[dict[str, object]]) -> None:
    await session.execute(insert(OrderItem), items)


async def items(session: AsyncSession, order_id: UUID) -> list[OrderItem]:
    return list(
        await session.scalars(
            select(OrderItem).where(OrderItem.order_id == order_id).order_by(OrderItem.place)
        )
    )


async def lines(session: AsyncSession, order_id: UUID) -> list[Line]:
    rows = await session.execute(
        select(
            OrderItem.place,
            Zone.name,
            EventPlace.section,
            EventPlace.row_label,
            EventPlace.seat_label,
            OrderItem.price_kop,
            OrderItem.fee_kop,
            Ticket.id,
            Ticket.status,
        )
        .join(
            EventPlace,
            (EventPlace.event_id == OrderItem.event_id) & (EventPlace.place == OrderItem.place),
        )
        .join(Zone, Zone.id == EventPlace.zone_id)
        .outerjoin(
            Ticket, (Ticket.order_id == OrderItem.order_id) & (Ticket.place == OrderItem.place)
        )
        .where(OrderItem.order_id == order_id)
        .order_by(OrderItem.place)
    )
    return [Line(*row) for row in rows]


async def payments_of(session: AsyncSession, order_id: UUID) -> list[Payment]:
    return list(
        await session.scalars(
            select(Payment).where(Payment.order_id == order_id).order_by(Payment.id)
        )
    )


async def issue_tickets(session: AsyncSession, order: Order, places: Sequence[int]) -> None:
    await session.execute(
        insert(Ticket),
        [
            {
                "organiser_id": order.organiser_id,
                "event_id": order.event_id,
                "order_id": order.id,
                "place": place,
            }
            for place in places
        ],
    )


async def void_tickets(
    session: AsyncSession,
    order_id: UUID,
    places: Sequence[int],
    *,
    statuses: Collection[str],
    now: datetime,
) -> list[int]:
    """Make the tickets worthless that are in one of `statuses`. Returns the places voided."""
    voided = await session.scalars(
        update(Ticket)
        .where(Ticket.order_id == order_id, Ticket.place.in_(places), Ticket.status.in_(statuses))
        .values(status="void", voided_at=now)
        .returning(Ticket.place)
        .execution_options(synchronize_session=False)
    )
    return sorted(voided)


async def orders_page(
    session: AsyncSession,
    event_id: UUID,
    *,
    before: UUID | None,
    how_many: int,
) -> list[Order]:
    """The newest first. Ids are made in order of time, so they are the cursor as well."""
    return await _newest(session, Order.event_id == event_id, before, how_many)


async def orders_of_buyer(
    session: AsyncSession, email: str, *, before: UUID | None, how_many: int
) -> list[Order]:
    return await _newest(session, Order.email == email, before, how_many)


async def _newest(
    session: AsyncSession, which: ColumnElement[bool], before: UUID | None, how_many: int
) -> list[Order]:
    query = select(Order).where(which).order_by(Order.id.desc()).limit(how_many)
    if before is not None:
        query = query.where(Order.id < before)
    return list(await session.scalars(query))


async def unsettled_of_event(
    session: AsyncSession, event_id: UUID, *, after: UUID, how_many: int
) -> list[UUID]:
    """Orders that hold places or money, a page at a time."""
    return list(
        await session.scalars(
            select(Order.id)
            .where(
                Order.event_id == event_id,
                Order.status.in_(("reserved", "awaiting_payment", "paid")),
                Order.id > after,
            )
            .order_by(Order.id)
            .limit(how_many)
        )
    )


async def by_number(session: AsyncSession, number: str) -> Order | None:
    return await session.scalar(select(Order).where(Order.number == number))
