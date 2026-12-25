"""What goes over the wire. Unknown fields are refused, so a typo is not silently ignored."""

from typing import Annotated

from pydantic import BaseModel, BeforeValidator, ConfigDict, StringConstraints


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
