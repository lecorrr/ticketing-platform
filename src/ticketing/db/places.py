"""Taking places and letting them go. This is where many people want the same rows at once.

Whoever takes places locks their rows first and skips rows that somebody else has locked. So
nobody waits: a place that is being bought right now counts as taken, and the answer comes at
once. Skipping also means that two buyers who want overlapping places cannot deadlock.
"""

from collections.abc import Sequence
from dataclasses import dataclass
from uuid import UUID

from sqlalchemy import func, select, text, update
from sqlalchemy.ext.asyncio import AsyncSession

from ticketing.db.models import EventPlace, Zone


@dataclass(frozen=True, slots=True)
class PricedPlace:
    place: int
    price_kop: int


async def lock_free(
    session: AsyncSession, event_id: UUID, wanted: Sequence[int]
) -> list[PricedPlace]:
    """Those of the wanted places that are free, locked for this transaction."""
    rows = await session.execute(
        select(EventPlace.place, Zone.price_kop)
        .join(Zone, Zone.id == EventPlace.zone_id)
        .where(
            EventPlace.event_id == event_id,
            EventPlace.place.in_(wanted),
            EventPlace.status == "free",
        )
        .order_by(EventPlace.place)
        .with_for_update(of=EventPlace, skip_locked=True)
    )
    return [PricedPlace(place, price) for place, price in rows]


async def lock_standing(
    session: AsyncSession, event_id: UUID, zone_id: UUID, quantity: int
) -> list[PricedPlace]:
    """Any free standing places of a zone: they are all the same."""
    rows = await session.execute(
        select(EventPlace.place, Zone.price_kop)
        .join(Zone, Zone.id == EventPlace.zone_id)
        .where(
            EventPlace.event_id == event_id,
            EventPlace.zone_id == zone_id,
            EventPlace.status == "free",
        )
        .order_by(EventPlace.place)
        .limit(quantity)
        .with_for_update(of=EventPlace, skip_locked=True)
    )
    return [PricedPlace(place, price) for place, price in rows]


async def free_in_zone(session: AsyncSession, event_id: UUID, zone_id: UUID) -> list[int]:
    return list(
        await session.scalars(
            select(EventPlace.place)
            .where(
                EventPlace.event_id == event_id,
                EventPlace.zone_id == zone_id,
                EventPlace.status == "free",
            )
            .order_by(EventPlace.place)
        )
    )


async def kind_of_zone(session: AsyncSession, event_id: UUID, zone_id: UUID) -> str | None:
    """'seat' or 'standing'; None if the event has no such zone. A zone never mixes the two."""
    return await session.scalar(
        select(EventPlace.kind)
        .where(EventPlace.event_id == event_id, EventPlace.zone_id == zone_id)
        .limit(1)
    )


async def give_to(
    session: AsyncSession, event_id: UUID, places: Sequence[int], *, order_id: UUID, status: str
) -> None:
    """Write down whose they are. The caller has locked them."""
    await session.execute(
        update(EventPlace)
        .where(EventPlace.event_id == event_id, EventPlace.place.in_(places))
        .values(status=status, order_id=order_id)
        .execution_options(synchronize_session=False)
    )


async def of_order(session: AsyncSession, order_id: UUID, *, status: str) -> list[int]:
    """The places an order has in this status, locked."""
    return list(
        await session.scalars(
            select(EventPlace.place)
            .where(EventPlace.order_id == order_id, EventPlace.status == status)
            .order_by(EventPlace.place)
            .with_for_update()
        )
    )


async def free(
    session: AsyncSession, order_id: UUID, places: Sequence[int] | None = None
) -> list[int]:
    """Let an order's places go, all of them or some. Returns the ones that became free."""
    query = update(EventPlace).where(EventPlace.order_id == order_id)
    if places is not None:
        query = query.where(EventPlace.place.in_(places))
    freed = await session.scalars(
        query.values(status="free", order_id=None)
        .returning(EventPlace.place)
        .execution_options(synchronize_session=False)
    )
    return sorted(freed)


async def set_blocked(
    session: AsyncSession, event_id: UUID, places: Sequence[int], *, blocked: bool
) -> list[int]:
    """Take places out of the sale or put them back. Held and sold ones stay as they are."""
    before, after = ("free", "blocked") if blocked else ("blocked", "free")
    changed = await session.scalars(
        update(EventPlace)
        .where(
            EventPlace.event_id == event_id,
            EventPlace.place.in_(places),
            EventPlace.status == before,
        )
        .values(status=after)
        .returning(EventPlace.place)
        .execution_options(synchronize_session=False)
    )
    return sorted(changed)


async def availability(session: AsyncSession, event_id: UUID) -> tuple[list[int], dict[UUID, int]]:
    """The numbers of the places that are not free, and how many are free in each zone."""
    taken = await session.scalars(
        select(EventPlace.place).where(EventPlace.event_id == event_id, EventPlace.status != "free")
    )
    free_places = await session.execute(
        select(EventPlace.zone_id, func.count())
        .where(EventPlace.event_id == event_id, EventPlace.status == "free")
        .group_by(EventPlace.zone_id)
    )
    return list(taken), {zone: count for zone, count in free_places}


_BUYER_LOCK = text("SELECT pg_advisory_xact_lock(hashtextextended(:who, 0))")


async def lock_buyer(session: AsyncSession, event_id: UUID, email: str) -> None:
    """One order at a time for one buyer of one event. Without it, two requests at once would each
    count the places bought so far and both stay under the limit."""
    await session.execute(_BUYER_LOCK, {"who": f"{event_id}/{email}"})
