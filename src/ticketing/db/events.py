"""Statements about halls, events and how they are shown."""

from collections.abc import Sequence
from datetime import datetime
from uuid import UUID

from sqlalchemy import insert, select, tuple_
from sqlalchemy.ext.asyncio import AsyncSession

from ticketing.db.models import Event, EventPlace, Hall, Zone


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
