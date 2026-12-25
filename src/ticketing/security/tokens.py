"""The tokens the program hands out."""

import base64
import hmac
from hashlib import sha256
from uuid import UUID

from ticketing.core.errors import AuthenticationError
from ticketing.security.keys import KeyRing


def _encode(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).decode().rstrip("=")


class ObjectTokens:
    """A password for one object, computed from its id, so it is stored nowhere and a repeated
    request can be answered with the same one. Buyers have no accounts; this is how an order knows
    its owner."""

    def __init__(self, keys: KeyRing, purpose: str) -> None:
        self._key = keys.key(purpose)

    def issue(self, object_id: UUID, version: int = 1) -> str:
        return _encode(hmac.digest(self._key, object_id.bytes + version.to_bytes(4), sha256))

    def matches(self, token: str, object_id: UUID, version: int = 1) -> bool:
        return hmac.compare_digest(self.issue(object_id, version).encode(), token.encode())


class InvitationTokens:
    """What an invitation's link carries: whose it is and a password for that. `version` goes up
    with every new invitation, which ends the older ones."""

    _IDS = 32

    def __init__(self, keys: KeyRing) -> None:
        self._tokens = ObjectTokens(keys, "invitation")

    def issue(self, organiser_id: UUID, staff_id: UUID, version: int) -> str:
        ids = _encode(organiser_id.bytes + staff_id.bytes)
        return f"{ids}.{self._tokens.issue(staff_id, version)}"

    def ids(self, token: str) -> tuple[UUID, UUID]:
        """Organiser and staff member. Only a claim until `matches` has said yes."""
        ids = token.partition(".")[0]
        try:
            raw = base64.urlsafe_b64decode(ids + "=" * (-len(ids) % 4))
        except ValueError:
            raw = b""
        if len(raw) != self._IDS:
            raise AuthenticationError("this invitation is not valid")
        return UUID(bytes=raw[:16]), UUID(bytes=raw[16:])

    def matches(self, token: str, staff_id: UUID, version: int) -> bool:
        return self._tokens.matches(token.partition(".")[2], staff_id, version)
