"""An organiser's own side: halls and events."""

from datetime import datetime
from typing import Annotated, Any, Self
from uuid import UUID

from fastapi import APIRouter, Depends, Query, status
from pydantic import Field, model_validator

from ticketing.api.deps import Allowed, Wired
from ticketing.api.gate import Gated
from ticketing.api.routes.public import ZoneAnswer, uuid_cursor
from ticketing.api.schemas import Answer, Body, Moment, Name, write_cursor
from ticketing.core.access import Permission, Principal
from ticketing.core.zones import Cover, ZoneSpec
from ticketing.db.models import Event
from ticketing.services.events import EventSpec, HallSpec

router = APIRouter(prefix="/v1/organiser", tags=["organiser"], route_class=Gated)

EventReader = Annotated[Principal, Depends(Allowed(Permission.EVENTS_READ))]
EventWriter = Annotated[Principal, Depends(Allowed(Permission.EVENTS_WRITE))]
EventCanceller = Annotated[Principal, Depends(Allowed(Permission.EVENTS_CANCEL))]

Label = Annotated[str, Field(min_length=1, max_length=50)]


class RowPlan(Body):
    label: Annotated[str, Field(min_length=1, max_length=8)]
    # Stretches of seats with an aisle between them: ["1-10", "11-20"].
    seats: Annotated[
        list[Annotated[str, Field(min_length=1, max_length=9)]], Field(min_length=1, max_length=10)
    ]


class SectionPlan(Body):
    name: Label
    rows: Annotated[list[RowPlan], Field(default_factory=list, max_length=200)]
    standing: Annotated[int, Field(ge=0, le=20_000)] = 0

    @model_validator(mode="after")
    def _one_kind(self) -> Self:
        if bool(self.rows) == bool(self.standing):
            raise ValueError("a section has either rows or standing room")
        return self


class NewHall(Body):
    name: Name
    city: Annotated[str, Field(min_length=1, max_length=100)]
    address: Annotated[str, Field(min_length=1, max_length=300)]
    # The best places first: that is the order "the best two together" are looked for in.
    plan: Annotated[list[SectionPlan], Field(min_length=1, max_length=100)]


class HallAnswer(Answer):
    id: UUID
    name: str
    city: str
    address: str
    capacity: int
    plan: list[dict[str, Any]]


class CoverBody(Body):
    section: Label
    rows: list[str] | None = None


class NewZone(Body):
    name: Annotated[str, Field(min_length=1, max_length=100)]
    price_kop: Annotated[int, Field(ge=100, le=10_000_000)]
    covers: Annotated[list[CoverBody], Field(min_length=1, max_length=100)]


class NewEvent(Body):
    hall_id: UUID
    title: Name
    description: Annotated[str, Field(max_length=5000)] = ""
    starts_at: Moment
    sale_opens_at: Moment
    sale_closes_at: Moment
    waiting_room: bool = False
    shoppers: Annotated[int, Field(ge=1, le=10_000)] = 200
    max_places: Annotated[int, Field(ge=1, le=20)] = 6
    zones: Annotated[list[NewZone], Field(min_length=1, max_length=50)]


class Blocking(Body):
    places: Annotated[list[int], Field(min_length=1, max_length=2000)]
    blocked: bool


class Created(Answer):
    id: UUID


class ChangedPlaces(Answer):
    places: list[int]


class EventLine(Answer):
    id: UUID
    title: str
    hall: str
    status: str
    starts_at: datetime
    sale_opens_at: datetime
    sale_closes_at: datetime


class EventsPage(Answer):
    items: list[EventLine]
    next_cursor: str | None


class OwnEvent(EventLine):
    description: str
    waiting_room: bool
    shoppers: int
    max_places: int
    fee_bps: int
    zones: list[ZoneAnswer]


def _line(event: Event, hall: str) -> dict[str, Any]:
    return {
        "id": event.id,
        "title": event.title,
        "hall": hall,
        "status": event.status,
        "starts_at": event.starts_at,
        "sale_opens_at": event.sale_opens_at,
        "sale_closes_at": event.sale_closes_at,
    }


@router.post("/halls", status_code=status.HTTP_201_CREATED)
async def add_hall(body: NewHall, principal: EventWriter, container: Wired) -> Created:
    hall_id = await container.events.add_hall(
        principal,
        HallSpec(
            name=body.name,
            city=body.city,
            address=body.address,
            plan=[section.model_dump() for section in body.plan],
        ),
    )
    return Created(id=hall_id)


@router.get("/halls")
async def halls(principal: EventReader, container: Wired) -> list[HallAnswer]:
    return [HallAnswer.model_validate(hall) for hall in await container.events.halls(principal)]


@router.post("/events", status_code=status.HTTP_201_CREATED)
async def draft_event(body: NewEvent, principal: EventWriter, container: Wired) -> Created:
    zones = tuple(
        ZoneSpec(
            zone.name,
            zone.price_kop,
            tuple(
                Cover(cover.section, None if cover.rows is None else frozenset(cover.rows))
                for cover in zone.covers
            ),
        )
        for zone in body.zones
    )
    fields = body.model_dump(exclude={"zones"})
    return Created(id=await container.events.draft(principal, EventSpec(**fields, zones=zones)))


@router.get("/events")
async def events(
    principal: EventReader,
    container: Wired,
    cursor: Annotated[str | None, Query(max_length=200)] = None,
    limit: Annotated[int, Query(ge=1, le=100)] = 20,
) -> EventsPage:
    found = await container.events.page(principal, before=uuid_cursor(cursor), how_many=limit)
    last = found[-1][0] if len(found) == limit else None
    return EventsPage(
        items=[EventLine(**_line(event, hall)) for event, hall in found],
        next_cursor=write_cursor(last.starts_at, last.id) if last else None,
    )


@router.get("/events/{event_id}")
async def own_event(event_id: UUID, principal: EventReader, container: Wired) -> OwnEvent:
    event, hall, zones = await container.events.one(principal, event_id)
    return OwnEvent(
        **_line(event, hall.name),
        description=event.description,
        waiting_room=event.waiting_room,
        shoppers=event.shoppers,
        max_places=event.max_places,
        fee_bps=event.fee_bps,
        zones=[ZoneAnswer.model_validate(zone) for zone in zones],
    )


@router.post("/events/{event_id}/publish", status_code=status.HTTP_204_NO_CONTENT)
async def publish(event_id: UUID, principal: EventWriter, container: Wired) -> None:
    await container.events.publish(principal, event_id)


@router.post("/events/{event_id}/cancel", status_code=status.HTTP_202_ACCEPTED)
async def cancel(event_id: UUID, principal: EventCanceller, container: Wired) -> None:
    """The sale stops at once. The refunds follow in the background."""
    await container.events.cancel(principal, event_id)


@router.post("/events/{event_id}/blocked-places")
async def block(
    event_id: UUID, body: Blocking, principal: EventWriter, container: Wired
) -> ChangedPlaces:
    changed = await container.events.block(principal, event_id, body.places, blocked=body.blocked)
    return ChangedPlaces(places=changed)
