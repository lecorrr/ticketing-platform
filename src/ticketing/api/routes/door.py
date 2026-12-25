"""For the phones at the entrance."""

from datetime import datetime
from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Depends

from ticketing.api.deps import Allowed, Wired
from ticketing.api.gate import Gated
from ticketing.api.schemas import Answer
from ticketing.core.access import Permission, Principal

router = APIRouter(prefix="/v1/door", tags=["door"], route_class=Gated)

Doorkeeper = Annotated[Principal, Depends(Allowed(Permission.DOOR_SCAN))]


class DoorEvent(Answer):
    id: UUID
    title: str
    hall: str
    starts_at: datetime


class NotWelcome(Answer):
    ticket_id: UUID
    status: Literal["used", "void"]


class DoorListAnswer(Answer):
    event_id: UUID
    title: str
    starts_at: datetime
    # Ed25519, base64url. With it a phone checks codes without a connection.
    public_key: str
    not_welcome: list[NotWelcome]
    admitted: int
    tickets: int


@router.get("/events")
async def events(principal: Doorkeeper, container: Wired) -> list[DoorEvent]:
    """The ones of tonight."""
    return [
        DoorEvent(id=event.id, title=event.title, hall=hall, starts_at=event.starts_at)
        for event, hall in await container.door.events(principal)
    ]


@router.get("/events/{event_id}")
async def door_list(event_id: UUID, principal: Doorkeeper, container: Wired) -> DoorListAnswer:
    """What a phone keeps for the time it has no connection."""
    found = await container.door.door_list(principal, event_id)
    return DoorListAnswer(
        event_id=found.event.id,
        title=found.event.title,
        starts_at=found.event.starts_at,
        public_key=found.public_key,
        not_welcome=[
            NotWelcome.model_validate({"ticket_id": ticket, "status": status})
            for ticket, status in found.not_welcome
        ],
        admitted=found.admitted,
        tickets=found.tickets,
    )
