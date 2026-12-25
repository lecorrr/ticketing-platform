"""What anybody may see without saying who they are."""

from datetime import datetime
from uuid import UUID

from fastapi import APIRouter

from ticketing.api.gate import Gated
from ticketing.api.schemas import Answer, read_cursor
from ticketing.core.errors import InvalidRequestError

router = APIRouter(prefix="/v1/events", tags=["events"], route_class=Gated)


class ZoneAnswer(Answer):
    id: UUID
    name: str
    price_kop: int


def uuid_cursor(cursor: str | None) -> tuple[datetime, UUID] | None:
    parsed = read_cursor(cursor)
    if parsed is None:
        return None
    try:
        return parsed[0], UUID(parsed[1])
    except ValueError:
        raise InvalidRequestError("this cursor did not come from here") from None
