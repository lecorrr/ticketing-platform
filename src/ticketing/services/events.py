"""An organiser's halls and events, from the first draft to the end of the sale."""

from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from ticketing.core.access import Principal
from ticketing.core.errors import ConflictError, InvalidRequestError, NotFoundError
from ticketing.core.plan import number_places, sections_from
from ticketing.core.zones import ZoneSpec, assign_zones
from ticketing.db import events, people, places
from ticketing.db.models import Event, Hall, Organiser, Zone
from ticketing.db.outbox import Topic, announce
from ticketing.db.session import Database, violated
from ticketing.store.live import LiveMap


@dataclass(frozen=True, slots=True)
class HallSpec:
    name: str
    city: str
    address: str
    plan: list[dict[str, Any]]


@dataclass(frozen=True, slots=True)
class EventSpec:
    hall_id: UUID
    title: str
    description: str
    starts_at: datetime
    sale_opens_at: datetime
    sale_closes_at: datetime
    waiting_room: bool
    shoppers: int
    max_places: int
    zones: tuple[ZoneSpec, ...]


class EventService:
    def __init__(self, *, database: Database, live: LiveMap, clock: Callable[[], datetime]) -> None:
        self._database = database
        self._live = live
        self._clock = clock

    async def add_hall(self, principal: Principal, spec: HallSpec) -> UUID:
        capacity = len(number_places(sections_from(spec.plan)))
        hall = Hall(
            organiser_id=principal.organiser_id,
            name=spec.name,
            city=spec.city,
            address=spec.address,
            plan=spec.plan,
            capacity=capacity,
        )
        try:
            async with self._database.as_organiser(principal.organiser_id) as session:
                session.add(hall)
                await session.flush()
                await self._record(session, principal, "hall_added", hall.id)
        except IntegrityError as error:
            if violated(error) == "halls_one_per_name":
                raise ConflictError("there is a hall with this name already") from error
            raise
        return hall.id

    async def halls(self, principal: Principal) -> list[Hall]:
        async with self._database.as_organiser(principal.organiser_id) as session:
            return await events.halls(session)

    async def draft(self, principal: Principal, spec: EventSpec) -> UUID:
        """A new event nobody can see yet, with a price on every place of its hall."""
        self._refuse_wrong_times(spec)
        async with self._database.as_organiser(principal.organiser_id) as session:
            hall = await session.get(Hall, spec.hall_id)
            organiser = await session.get(Organiser, principal.organiser_id)
            if hall is None or organiser is None:
                raise NotFoundError("no such hall")
            numbered = number_places(sections_from(hall.plan))
            zone_of_place = assign_zones(numbered, spec.zones)
            event = Event(
                organiser_id=principal.organiser_id,
                hall_id=hall.id,
                title=spec.title,
                description=spec.description,
                starts_at=spec.starts_at,
                sale_opens_at=spec.sale_opens_at,
                sale_closes_at=spec.sale_closes_at,
                waiting_room=spec.waiting_room,
                shoppers=spec.shoppers,
                max_places=spec.max_places,
                fee_bps=organiser.fee_bps,
            )
            session.add(event)
            await session.flush()
            rows = [
                Zone(
                    organiser_id=principal.organiser_id,
                    event_id=event.id,
                    position=position,
                    name=zone.name,
                    price_kop=zone.price_kop,
                )
                for position, zone in enumerate(spec.zones)
            ]
            session.add_all(rows)
            await session.flush()
            await events.add_places(
                session,
                [
                    {
                        "event_id": event.id,
                        "place": place.number,
                        "organiser_id": principal.organiser_id,
                        "zone_id": rows[zone].id,
                        "kind": place.kind,
                        "section": place.section,
                        "row_label": place.row,
                        "seat_label": place.seat,
                        "x": place.x,
                        "y": place.y,
                    }
                    for place, zone in zip(numbered, zone_of_place, strict=True)
                ],
            )
            await self._record(session, principal, "event_drafted", event.id)
            return event.id

    def _refuse_wrong_times(self, spec: EventSpec) -> None:
        if not spec.sale_opens_at < spec.sale_closes_at <= spec.starts_at:
            raise InvalidRequestError("the sale has to open, then close, then the event starts")
        if spec.starts_at <= self._clock():
            raise InvalidRequestError("the event has started already")
        names = [zone.name for zone in spec.zones]
        if len(set(names)) != len(names):
            raise InvalidRequestError("two zones have the same name")

    async def publish(self, principal: Principal, event_id: UUID) -> None:
        async with self._database.as_organiser(principal.organiser_id) as session:
            event = await _locked(session, event_id)
            if event.status == "cancelled":
                raise ConflictError("this event is cancelled")
            if event.status == "draft":
                event.status = "published"
                event.published_at = self._clock()
                await self._record(session, principal, "event_published", event.id)

    async def cancel(self, principal: Principal, event_id: UUID) -> None:
        """Stop the sale now. A job then gives everybody their money back."""
        async with self._database.as_organiser(principal.organiser_id) as session:
            event = await _locked(session, event_id)
            if event.status == "draft":
                raise ConflictError("a draft has nothing to cancel")
            if event.status == "published":
                event.status = "cancelled"
                event.cancelled_at = self._clock()
                await self._record(session, principal, "event_cancelled", event.id)
                await announce(
                    session,
                    Topic.REFUND_EVENT,
                    organiser_id=principal.organiser_id,
                    object_id=event.id,
                )

    async def block(
        self, principal: Principal, event_id: UUID, wanted: Sequence[int], *, blocked: bool
    ) -> list[int]:
        """Keep places out of the sale, for guests or behind a camera, or put them back."""
        async with self._database.as_organiser(principal.organiser_id) as session:
            event = await _locked(session, event_id)
            changed = await places.set_blocked(session, event.id, wanted, blocked=blocked)
            if changed:
                await self._record(
                    session,
                    principal,
                    "places_blocked" if blocked else "places_unblocked",
                    event.id,
                    {"places": changed},
                )
        if blocked:
            await self._live.announce(event_id, taken=changed)
        else:
            await self._live.announce(event_id, freed=changed)
        return changed

    async def page(
        self, principal: Principal, *, before: tuple[datetime, UUID] | None, how_many: int
    ) -> list[tuple[Event, str]]:
        async with self._database.as_organiser(principal.organiser_id) as session:
            return await events.events_page(session, before=before, how_many=how_many)

    async def one(self, principal: Principal, event_id: UUID) -> tuple[Event, Hall, list[Zone]]:
        async with self._database.as_organiser(principal.organiser_id) as session:
            found = await events.event_with_hall(session, event_id)
            if found is None:
                raise NotFoundError("no such event")
            return *found, await events.zones(session, event_id)

    async def _record(
        self,
        session: AsyncSession,
        principal: Principal,
        action: str,
        object_id: UUID,
        details: dict[str, Any] | None = None,
    ) -> None:
        await people.record(
            session,
            action,
            organiser_id=principal.organiser_id,
            staff_id=principal.staff_id,
            object_id=object_id,
            details=details,
        )


async def _locked(session: AsyncSession, event_id: UUID) -> Event:
    # NO KEY UPDATE leaves the row readable by the foreign keys of orders, so changing an event
    # does not stop its sale for a moment.
    event = await session.scalar(
        select(Event).where(Event.id == event_id).with_for_update(key_share=True)
    )
    if event is None:
        raise NotFoundError("no such event")
    return event
