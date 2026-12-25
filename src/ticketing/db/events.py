"""Statements about halls, events and how they are shown."""

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from uuid import UUID

from sqlalchemy import insert, select, text, tuple_
from sqlalchemy.ext.asyncio import AsyncSession

from ticketing.db.models import Event, EventPlace, Hall, Zone


@dataclass(frozen=True, slots=True)
class Upcoming:
    id: UUID
    title: str
    starts_at: datetime
    sale_opens_at: datetime
    sale_closes_at: datetime
    hall: str
    city: str
    address: str
    from_kop: int


@dataclass(frozen=True, slots=True)
class MapPlace:
    place: int
    zone_id: UUID
    kind: str
    section: str
    row_label: str | None
    seat_label: str | None
    x: int
    y: int


async def organiser_of_event(session: AsyncSession, event_id: UUID) -> UUID | None:
    """None for a draft as well: buyers do not learn that it exists."""
    found: UUID | None = await session.scalar(
        text("SELECT lookup.organiser_of_event(:event)"), {"event": event_id}
    )
    return found


async def upcoming(
    session: AsyncSession, *, city: str | None, after: tuple[datetime, UUID] | None, how_many: int
) -> list[Upcoming]:
    rows = await session.execute(
        text("""
            SELECT id, title, starts_at, sale_opens_at, sale_closes_at, hall, city, address,
                   from_kop
            FROM lookup.upcoming_events(:city, :after_start, :after_id, :how_many)
        """),
        {
            "city": city,
            "after_start": after[0] if after else None,
            "after_id": after[1] if after else None,
            "how_many": how_many,
        },
    )
    return [Upcoming(*row) for row in rows]


async def halls(session: AsyncSession) -> list[Hall]:
    return list(await session.scalars(select(Hall).order_by(Hall.name)))


async def event_with_hall(session: AsyncSession, event_id: UUID) -> tuple[Event, Hall] | None:
    row = (
        await session.execute(
            select(Event, Hall).join(Hall, Hall.id == Event.hall_id).where(Event.id == event_id)
        )
    ).one_or_none()
    return (row[0], row[1]) if row else None


async def zones(session: AsyncSession, event_id: UUID) -> list[Zone]:
    return list(
        await session.scalars(select(Zone).where(Zone.event_id == event_id).order_by(Zone.position))
    )


async def events_page(
    session: AsyncSession, *, before: tuple[datetime, UUID] | None, how_many: int
) -> list[tuple[Event, str]]:
    """An organiser's events, the latest first, each with the name of its hall."""
    query = (
        select(Event, Hall.name)
        .join(Hall, Hall.id == Event.hall_id)
        .order_by(Event.starts_at.desc(), Event.id.desc())
        .limit(how_many)
    )
    if before is not None:
        query = query.where(tuple_(Event.starts_at, Event.id) < before)
    return [(event, hall) for event, hall in await session.execute(query)]


async def add_places(session: AsyncSession, rows: Sequence[dict[str, object]]) -> None:
    await session.execute(insert(EventPlace), rows)


async def places_for_map(session: AsyncSession, event_id: UUID) -> list[MapPlace]:
    rows = await session.execute(
        select(
            EventPlace.place,
            EventPlace.zone_id,
            EventPlace.kind,
            EventPlace.section,
            EventPlace.row_label,
            EventPlace.seat_label,
            EventPlace.x,
            EventPlace.y,
        )
        .where(EventPlace.event_id == event_id)
        .order_by(EventPlace.place)
    )
    return [MapPlace(*row) for row in rows]
