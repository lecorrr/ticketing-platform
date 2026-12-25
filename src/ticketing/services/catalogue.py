"""What everybody may see: the events on sale, their seat maps and what is still free."""

import asyncio
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import datetime
from uuid import UUID

from ticketing.core.errors import NotFoundError
from ticketing.db import events
from ticketing.db.events import Upcoming
from ticketing.db.models import Event, Hall, Zone
from ticketing.db.session import Database
from ticketing.services.owners import Owners

_FRESH_S = 1.0
_EVENT_FRESH_S = 5.0
_MAP_FRESH_S = 3600.0
# A map of twenty thousand places is 400 KB, the other answers are small.
_MAPS = 64


class FreshFor[V]:
    """Answers kept for a moment. However many people ask for the same thing at once, a process
    looks it up once and everybody gets that answer.

    It lives in the process and not in Redis. With a handful of processes the database gets a
    handful of queries a second for an event, whatever the crowd, and that stays true when Redis
    is down.
    """

    def __init__(self, seconds: float, now: Callable[[], float], *, most: int = 512) -> None:
        self._seconds = seconds
        self._now = now
        self._most = most
        self._kept: dict[UUID, tuple[float, asyncio.Task[V]]] = {}

    def __len__(self) -> int:
        return len(self._kept)

    async def get(self, key: UUID, look_up: Callable[[], Awaitable[V]]) -> V:
        now = self._now()
        kept = self._kept.get(key)
        if kept is None or self._is_over(*kept, now):
            if len(self._kept) >= self._most:
                self._kept.clear()
            kept = (now, asyncio.ensure_future(_run(look_up)))
            self._kept[key] = kept
        # Shielded, or the first visitor who closes the page would cancel it for all of them.
        return await asyncio.shield(kept[1])

    def _is_over(self, since: float, task: asyncio.Task[V], now: float) -> bool:
        if not task.done():
            return False  # a slow database does not get faster by being asked twice
        failed = task.cancelled() or task.exception() is not None
        return failed or now - since > self._seconds


async def _run[V](look_up: Callable[[], Awaitable[V]]) -> V:
    return await look_up()


@dataclass(frozen=True, slots=True)
class PublicEvent:
    event: Event
    hall: Hall
    zones: list[Zone]


@dataclass(frozen=True, slots=True)
class Document:
    """Ready-made JSON with a name for its version."""

    body: bytes
    etag: str


@dataclass(frozen=True, slots=True)
class Availability:
    document: Document
    places_left: int


class Catalogue:
    def __init__(
        self, *, database: Database, owners: Owners, monotonic: Callable[[], float]
    ) -> None:
        self._database = database
        self._owners = owners
        self._events: FreshFor[PublicEvent] = FreshFor(_EVENT_FRESH_S, monotonic)

    async def upcoming(
        self, *, city: str | None, after: tuple[datetime, UUID] | None, how_many: int
    ) -> list[Upcoming]:
        async with self._database.as_nobody() as session:
            return await events.upcoming(session, city=city, after=after, how_many=how_many)

    async def event(self, event_id: UUID) -> PublicEvent:
        return await self._events.get(event_id, lambda: self._read_event(event_id))

    async def _read_event(self, event_id: UUID) -> PublicEvent:
        organiser_id = await self._owners.of_event(event_id)
        async with self._database.as_organiser(organiser_id) as session:
            found = await events.event_with_hall(session, event_id)
            if found is None:
                raise NotFoundError("no such event")
            return PublicEvent(*found, await events.zones(session, event_id))
