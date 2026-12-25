"""What goes over the wire. Unknown fields are refused, so a typo is not silently ignored."""

import base64
import binascii
from datetime import datetime
from typing import Annotated

from pydantic import AwareDatetime, BaseModel, BeforeValidator, ConfigDict, StringConstraints

from ticketing.core.errors import InvalidRequestError


class Body(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class Answer(BaseModel):
    model_config = ConfigDict(from_attributes=True)


def _plain_address(value: object) -> object:
    """Lower case, and none of the characters that would start a new header in a letter."""
    if isinstance(value, str):
        return value.strip().lower()
    return value


# One @, a dot after it and no spaces. Whether anybody reads it, only a letter can tell.
Email = Annotated[
    str,
    BeforeValidator(_plain_address),
    StringConstraints(
        min_length=3, max_length=254, pattern=r"^[^@\s,;<>\"]+@[^@\s,;<>\"]+\.[^@\s,;<>\".]+$"
    ),
]
Name = Annotated[
    str,
    StringConstraints(strip_whitespace=True, min_length=1, max_length=200, pattern=r"^[^\r\n]+$"),
]
Moment = AwareDatetime


def write_cursor(at: datetime, last: object) -> str:
    """Where a page ended, as one opaque word. The next page starts after exactly this row, so
    rows that appear in the meantime neither repeat nor disappear."""
    return base64.urlsafe_b64encode(f"{at.isoformat()}|{last}".encode()).decode().rstrip("=")


def read_cursor(cursor: str | None) -> tuple[datetime, str] | None:
    if cursor is None:
        return None
    try:
        text = base64.b64decode(cursor + "=" * (-len(cursor) % 4), altchars=b"-_", validate=True)
        at, _, last = text.decode().partition("|")
        moment = datetime.fromisoformat(at)
    except (binascii.Error, ValueError):
        raise InvalidRequestError("this cursor did not come from here") from None
    if moment.tzinfo is None or not last:
        raise InvalidRequestError("this cursor did not come from here")
    return moment, last
