"""Whose an event or an order is."""

from collections.abc import Awaitable, Callable
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from ticketing.core.errors import NotFoundError
from ticketing.db import events, orders
from ticketing.db.session import Database

_MOST = 50_000


class Owners:
    """A visitor names an event or an order and not the organiser, and row-level security wants to
    know the organiser first. The answer never changes, so a process asks for it once."""

    def __init__(self, database: Database) -> None:
        self._database = database
        self._known: dict[UUID, UUID] = {}

    async def of_event(self, event_id: UUID) -> UUID:
        return await self._find(event_id, events.organiser_of_event, "event")

    async def of_order(self, order_id: UUID) -> UUID:
        return await self._find(order_id, orders.organiser_of_order, "order")

    async def _find(
        self,
        wanted: UUID,
        look_up: Callable[[AsyncSession, UUID], Awaitable[UUID | None]],
        what: str,
    ) -> UUID:
        known = self._known.get(wanted)
        if known is not None:
            return known
        async with self._database.as_nobody() as session:
            organiser_id = await look_up(session, wanted)
        if organiser_id is None:
            # Not remembered: a draft can be published a minute from now.
            raise NotFoundError(f"no such {what}")
        if len(self._known) >= _MOST:
            self._known.clear()
        self._known[wanted] = organiser_id
        return organiser_id
