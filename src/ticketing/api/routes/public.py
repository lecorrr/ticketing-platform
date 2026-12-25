"""What anybody may see without saying who they are."""

import asyncio
from collections.abc import AsyncIterator
from datetime import datetime
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Header, Query, Request, Response, status
from fastapi.responses import StreamingResponse

from ticketing.api.deps import Wired
from ticketing.api.gate import Gated
from ticketing.api.schemas import Answer, read_cursor, write_cursor
from ticketing.core.errors import InvalidRequestError
from ticketing.services.catalogue import Document

router = APIRouter(prefix="/v1/events", tags=["events"], route_class=Gated)

_HEARTBEAT_S = 15.0


class UpcomingEvent(Answer):
    id: UUID
    title: str
    starts_at: datetime
    sale_opens_at: datetime
    sale_closes_at: datetime
    hall: str
    city: str
    address: str
    from_kop: int


class EventsPage(Answer):
    items: list[UpcomingEvent]
    next_cursor: str | None


class ZoneAnswer(Answer):
    id: UUID
    name: str
    price_kop: int


class EventDetails(Answer):
    id: UUID
    title: str
    description: str
    starts_at: datetime
    sale_opens_at: datetime
    sale_closes_at: datetime
    status: str
    waiting_room: bool
    max_places: int
    fee_bps: int
    hall: str
    city: str
    address: str
    zones: list[ZoneAnswer]


def uuid_cursor(cursor: str | None) -> tuple[datetime, UUID] | None:
    parsed = read_cursor(cursor)
    if parsed is None:
        return None
    try:
        return parsed[0], UUID(parsed[1])
    except ValueError:
        raise InvalidRequestError("this cursor did not come from here") from None


@router.get("")
async def upcoming(
    container: Wired,
    response: Response,
    city: Annotated[str | None, Query(max_length=100)] = None,
    cursor: Annotated[str | None, Query(max_length=200)] = None,
    limit: Annotated[int, Query(ge=1, le=100)] = 20,
) -> EventsPage:
    items = await container.catalogue.upcoming(city=city, after=uuid_cursor(cursor), how_many=limit)
    response.headers["cache-control"] = "public, max-age=10"
    last = items[-1] if len(items) == limit else None
    return EventsPage(
        items=[UpcomingEvent.model_validate(item) for item in items],
        next_cursor=write_cursor(last.starts_at, last.id) if last else None,
    )


@router.get("/{event_id}")
async def event(event_id: UUID, container: Wired, response: Response) -> EventDetails:
    public = await container.catalogue.event(event_id)
    response.headers["cache-control"] = "public, max-age=5"
    found, hall = public.event, public.hall
    return EventDetails(
        id=found.id,
        title=found.title,
        description=found.description,
        starts_at=found.starts_at,
        sale_opens_at=found.sale_opens_at,
        sale_closes_at=found.sale_closes_at,
        status=found.status,
        waiting_room=found.waiting_room,
        max_places=found.max_places,
        fee_bps=found.fee_bps,
        hall=hall.name,
        city=hall.city,
        address=hall.address,
        zones=[ZoneAnswer.model_validate(zone) for zone in public.zones],
    )


@router.get("/{event_id}/map", response_class=Response)
async def seat_map(
    event_id: UUID,
    container: Wired,
    if_none_match: Annotated[str | None, Header()] = None,
) -> Response:
    document = await container.catalogue.seat_map(event_id)
    return _versioned(document, if_none_match, "public, max-age=3600")


@router.get("/{event_id}/availability", response_class=Response)
async def availability(
    event_id: UUID,
    container: Wired,
    if_none_match: Annotated[str | None, Header()] = None,
) -> Response:
    seen = await container.catalogue.availability(event_id)
    return _versioned(seen.document, if_none_match, "public, max-age=1")


def _versioned(document: Document, known: str | None, cache: str) -> Response:
    headers = {"etag": document.etag, "cache-control": cache}
    if known == document.etag:
        return Response(status_code=status.HTTP_304_NOT_MODIFIED, headers=headers)
    return Response(document.body, media_type="application/json", headers=headers)


@router.get("/{event_id}/live", response_class=StreamingResponse)
async def live(event_id: UUID, request: Request, container: Wired) -> StreamingResponse:
    """Server-sent events: `change` with places taken and freed, `resync` when some were lost."""
    await container.catalogue.event(event_id)
    # Looked at here as well, so that one too many gets a 503 and not a stream that ends at once.
    container.live.refuse_if_full()

    async def stream() -> AsyncIterator[str]:
        async with container.live.follow(event_id) as queue:
            yield "retry: 3000\n\n"
            while not await request.is_disconnected():
                try:
                    change = await asyncio.wait_for(queue.get(), timeout=_HEARTBEAT_S)
                except TimeoutError:
                    yield ": still here\n\n"
                    continue
                if change is None:
                    yield "event: resync\ndata: {}\n\n"
                    if container.live.ended:
                        return
                else:
                    yield f"event: change\ndata: {change}\n\n"

    # The proxy must pass each line on at once and not collect them.
    return StreamingResponse(
        stream(), media_type="text/event-stream", headers={"x-accel-buffering": "no"}
    )
