"""Letting people in.

A phone at the door checks a ticket's signature by itself. With a connection it also asks here,
and here the ticket is used up, under a lock: of two people with copies of one ticket the first
gets in. Without a connection the phone lets in whoever has a genuine code it has not seen, and
sends its scans later. Then a copy that got in through another door shows up as a second
admission, which is the most that can be had without a network.
"""

import base64
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from ticketing.core.access import Principal
from ticketing.core.errors import NotFoundError
from ticketing.db import tickets
from ticketing.db.models import Event
from ticketing.db.session import Database
from ticketing.security.tickets import TicketSigner

# Doors open before the event and stay open into the night.
_AHEAD = timedelta(hours=24)
_BACK = timedelta(hours=18)


@dataclass(frozen=True, slots=True)
class DoorList:
    """All a phone needs to work without a connection."""

    event: Event
    public_key: str
    not_welcome: list[tuple[UUID, str]]
    admitted: int
    tickets: int


class DoorService:
    def __init__(
        self, *, database: Database, signer: TicketSigner, clock: Callable[[], datetime]
    ) -> None:
        self._database = database
        self._signer = signer
        self._clock = clock

    async def events(self, principal: Principal) -> list[tuple[Event, str]]:
        now = self._clock()
        async with self._database.as_organiser(principal.organiser_id) as session:
            return await tickets.events_between(session, now - _BACK, now + _AHEAD)

    async def door_list(self, principal: Principal, event_id: UUID) -> DoorList:
        key = base64.urlsafe_b64encode(self._signer.public_key).decode().rstrip("=")
        async with self._database.as_organiser(principal.organiser_id) as session:
            event = await _event(session, event_id)
            return DoorList(
                event,
                key,
                await tickets.not_welcome(session, event_id),
                *await tickets.admitted(session, event_id),
            )


async def _event(session: AsyncSession, event_id: UUID) -> Event:
    event = await session.scalar(select(Event).where(Event.id == event_id, Event.status != "draft"))
    if event is None:
        raise NotFoundError("no such event")
    return event
