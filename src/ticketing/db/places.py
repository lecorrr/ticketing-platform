"""Taking places and letting them go. This is where many people want the same rows at once.

Whoever takes places locks their rows first and skips rows that somebody else has locked. So
nobody waits: a place that is being bought right now counts as taken, and the answer comes at
once. Skipping also means that two buyers who want overlapping places cannot deadlock.
"""

from collections.abc import Sequence
from uuid import UUID

from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from ticketing.db.models import EventPlace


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
