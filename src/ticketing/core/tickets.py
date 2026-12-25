"""The code in a ticket's QR.

It says which ticket, event and place it is and carries a signature over that, so a phone at the
entrance can tell a real ticket from an invented one without a connection. What it cannot tell
offline is whether somebody has already come in with a copy.
"""

import base64
import binascii
import struct
from dataclasses import dataclass
from enum import StrEnum
from uuid import UUID

PREFIX = "T1."
_BODY = struct.Struct(">16s16sI")
_SIGNATURE_LENGTH = 64


class TicketStatus(StrEnum):
    VALID = "valid"
    USED = "used"
    VOID = "void"


class ScanOutcome(StrEnum):
    ADMITTED = "admitted"
    ALREADY_USED = "already_used"
    VOID = "void"
    WRONG_EVENT = "wrong_event"
    FORGED = "forged"


@dataclass(frozen=True, slots=True)
class TicketClaim:
    ticket_id: UUID
    event_id: UUID
    place: int

    def to_bytes(self) -> bytes:
        return _BODY.pack(self.ticket_id.bytes, self.event_id.bytes, self.place)


def write_code(claim: TicketClaim, signature: bytes) -> str:
    if len(signature) != _SIGNATURE_LENGTH:
        raise ValueError(f"an Ed25519 signature has {_SIGNATURE_LENGTH} bytes")
    packed = base64.urlsafe_b64encode(claim.to_bytes() + signature)
    return PREFIX + packed.decode().rstrip("=")


def read_code(text: str) -> tuple[TicketClaim, bytes] | None:
    """The claim and its signature, still unchecked; None if this is not one of our codes."""
    if not text.startswith(PREFIX):
        return None
    packed = text.removeprefix(PREFIX).strip()
    try:
        raw = base64.b64decode(packed + "=" * (-len(packed) % 4), altchars=b"-_", validate=True)
    except (binascii.Error, ValueError):
        return None
    if len(raw) != _BODY.size + _SIGNATURE_LENGTH:
        return None
    ticket, event, place = _BODY.unpack(raw[: _BODY.size])
    return TicketClaim(UUID(bytes=ticket), UUID(bytes=event), place), raw[_BODY.size :]
