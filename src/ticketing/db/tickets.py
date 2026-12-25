"""Statements about tickets at the door."""

from datetime import datetime
from uuid import UUID

from sqlalchemy import case, func, literal, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from ticketing.db.models import Event, EventPlace, Hall, Scan, Ticket

# Written into the statement and not sent beside it. Only then does PostgreSQL know that its index
# of the tickets that are not valid, or not void, has them all.
_VALID = literal("valid", literal_execute=True)
_VOID = literal("void", literal_execute=True)


async def lock(session: AsyncSession, ticket_id: UUID) -> Ticket | None:
    return await session.get(Ticket, ticket_id, with_for_update=True, populate_existing=True)


async def not_welcome(session: AsyncSession, event_id: UUID) -> list[tuple[UUID, str]]:
    """Tickets whose signature is good and which do not open the door any more."""
    rows = await session.execute(
        select(Ticket.id, Ticket.status)
        .where(Ticket.event_id == event_id, Ticket.status != _VALID)
        .order_by(Ticket.id)
    )
    return [(row.id, row.status) for row in rows]


async def admitted(session: AsyncSession, event_id: UUID) -> tuple[int, int]:
    """How many people are in, and how many tickets there are."""
    row = (
        await session.execute(
            select(func.count(case((Ticket.status == "used", 1))), func.count()).where(
                Ticket.event_id == event_id, Ticket.status != _VOID
            )
        )
    ).one()
    return int(row[0]), int(row[1])


async def earlier_scan(session: AsyncSession, scan_id: UUID) -> Scan | None:
    return await session.get(Scan, scan_id)


async def write_scan(session: AsyncSession, scan: dict[str, object]) -> bool:
    """False if this scan is here already: the phone sent it twice."""
    written = await session.scalar(
        insert(Scan).values(scan).on_conflict_do_nothing().returning(Scan.id)
    )
    return written is not None


async def place(session: AsyncSession, event_id: UUID, number: int) -> EventPlace | None:
    return await session.get(EventPlace, (event_id, number))


async def events_between(
    session: AsyncSession, since: datetime, until: datetime
) -> list[tuple[Event, str]]:
    rows = await session.execute(
        select(Event, Hall.name)
        .join(Hall, Hall.id == Event.hall_id)
        .where(Event.status == "published", Event.starts_at >= since, Event.starts_at < until)
        .order_by(Event.starts_at, Event.id)
    )
    return [(row[0], row[1]) for row in rows]
