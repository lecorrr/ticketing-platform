"""The waiting room, from the visitor's side."""

import random
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta
from uuid import UUID, uuid4

from ticketing.core.errors import (
    AuthenticationError,
    ConflictError,
    PassNeededError,
    SaleClosedError,
)
from ticketing.core.waiting import estimate_wait_s, poll_after_s
from ticketing.db.models import Event
from ticketing.security.tokens import Pass, Passes
from ticketing.services.catalogue import Catalogue
from ticketing.store.waiting_room import Turn, WaitingRoom
from ticketing.telemetry import Metrics

OPENS_BEFORE_SALE = timedelta(hours=1)
# How long a visitor may choose places, and how long most of them take, for the estimate.
SHOPPING = timedelta(minutes=10)
USUAL_SHOPPING_S = 180


@dataclass(frozen=True, slots=True)
class Place:
    """Where a visitor stands in the line."""

    visitor: UUID
    turn: Turn
    ahead: int
    wait_s: int | None
    poll_after_s: int
    # For those who wait, so that they need not stand in line for something that is sold out.
    places_left: int | None = None
    visitor_pass: str | None = None
    until: datetime | None = None


class WaitingService:
    def __init__(
        self,
        *,
        catalogue: Catalogue,
        room: WaitingRoom,
        passes: Passes,
        metrics: Metrics,
        clock: Callable[[], datetime],
        draw: Callable[[], float] | None = None,
    ) -> None:
        self._catalogue = catalogue
        self._room = room
        self._passes = passes
        self._metrics = metrics
        self._clock = clock
        # The system's generator: a line that can be predicted can be cheated.
        self._draw = draw or random.SystemRandom().random

    async def join(self, event_id: UUID) -> Place:
        event = await self._event_with_room(event_id)
        now = self._clock()
        if now < event.sale_opens_at - OPENS_BEFORE_SALE:
            raise ConflictError("the waiting room opens an hour before the sale")
        if now >= event.sale_closes_at:
            raise SaleClosedError("the sale is over")
        visitor = uuid4()
        early = now < event.sale_opens_at
        await self._room.join(event_id, visitor, now=now, drawn=self._draw() if early else None)
        self._metrics.waiting.labels("joined").inc()
        return await self._ask(event, visitor, now)

    async def ask(self, event_id: UUID, visitor: UUID) -> Place:
        return await self._ask(await self._event_with_room(event_id), visitor, self._clock())

    async def _ask(self, event: Event, visitor: UUID, now: datetime) -> Place:
        is_open = event.sale_opens_at <= now < event.sale_closes_at
        standing = await self._room.ask(
            event.id,
            visitor,
            now=now,
            shoppers=event.shoppers,
            shopping=SHOPPING,
            is_open=is_open,
        )
        if standing.turn is Turn.INSIDE and standing.until is not None:
            self._metrics.waiting.labels("let_in").inc()
            token = self._passes.issue(
                Pass(visitor, event.id), now=now, lifetime=standing.until - now
            )
            return Place(visitor, Turn.INSIDE, 0, 0, 0, visitor_pass=token, until=standing.until)
        if standing.turn is Turn.UNKNOWN:
            return Place(visitor, Turn.UNKNOWN, 0, None, 0)
        if standing.turn is Turn.EARLY:
            # Nobody has a number yet, so there is nothing to ask for until the sale opens.
            opens_in_s = max(1, int((event.sale_opens_at - now).total_seconds()))
            return Place(visitor, Turn.EARLY, standing.count, opens_in_s, min(20, opens_in_s))
        return Place(
            visitor,
            Turn.WAITING,
            standing.count,
            estimate_wait_s(standing.count, shoppers=event.shoppers, shopping_s=USUAL_SHOPPING_S),
            poll_after_s(standing.count, shoppers=event.shoppers),
            places_left=(await self._catalogue.availability(event.id)).places_left,
        )

    async def _event_with_room(self, event_id: UUID) -> Event:
        event = (await self._catalogue.event(event_id)).event
        if not event.waiting_room:
            raise ConflictError("this event has no waiting room")
        if event.status != "published":
            raise SaleClosedError("this event is cancelled")
        return event

    def check_pass(self, event: Event, token: str | None) -> Pass | None:
        """The visitor's pass, where the event needs one."""
        if not event.waiting_room:
            return None
        if not token:
            raise PassNeededError("wait for your turn first")
        try:
            visitor_pass = self._passes.read(token, now=self._clock())
        except AuthenticationError as error:
            raise PassNeededError("your time to choose places is over; join again") from error
        if visitor_pass.event_id != event.id:
            raise PassNeededError("this pass is for another event")
        return visitor_pass

    async def leave(self, visitor_pass: Pass) -> None:
        await self._room.leave(visitor_pass.event_id, visitor_pass.pass_id)
