"""What goes over the wire. Unknown fields are refused, so a typo is not silently ignored."""

from pydantic import BaseModel, ConfigDict


class Body(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
