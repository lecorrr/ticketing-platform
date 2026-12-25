"""The tokens the program hands out."""

import base64
import hmac
import secrets
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from hashlib import sha256
from typing import Any
from uuid import UUID

import jwt

from ticketing.core.access import Principal, Role
from ticketing.core.errors import AuthenticationError
from ticketing.security.keys import KeyRing

_ALGORITHM = "HS256"
ACCESS_LIFETIME = timedelta(minutes=10)


def _encode(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).decode().rstrip("=")


class SignedTokens:
    """Short-lived signed claims of one kind. A token of another kind is refused: it is signed
    with another key and names another audience."""

    def __init__(self, keys: KeyRing, purpose: str) -> None:
        self._key = keys.key(purpose)
        self._purpose = purpose

    def issue(self, claims: dict[str, Any], *, now: datetime, lifetime: timedelta) -> str:
        return jwt.encode(
            {**claims, "aud": self._purpose, "iat": now, "exp": now + lifetime},
            self._key,
            algorithm=_ALGORITHM,
        )

    def read(self, token: str, *, now: datetime) -> dict[str, Any]:
        try:
            claims: dict[str, Any] = jwt.decode(
                token,
                self._key,
                algorithms=[_ALGORITHM],
                audience=self._purpose,
                options={
                    "require": ["exp", "iat", "aud"],
                    # Checked below, against the clock the program was given.
                    "verify_exp": False,
                    "verify_iat": False,
                },
            )
        except jwt.InvalidTokenError as error:
            raise AuthenticationError("this token is not valid") from error
        if claims["exp"] <= now.timestamp():
            raise AuthenticationError("this token has expired")
        return claims


class AccessTokens:
    """What staff send with every request. The role inside is trusted for ten minutes at most;
    after that the refresh reads it from the database again."""

    def __init__(self, keys: KeyRing) -> None:
        self._tokens = SignedTokens(keys, "staff-access")

    def issue(self, principal: Principal, *, now: datetime) -> str:
        fresh = principal.fresh_until
        return self._tokens.issue(
            {
                "sub": str(principal.staff_id),
                "org": str(principal.organiser_id),
                "sid": str(principal.session_id),
                "role": principal.role.value,
                "fresh_until": int(fresh.timestamp()) if fresh else None,
            },
            now=now,
            lifetime=ACCESS_LIFETIME,
        )

    def read(self, token: str, *, now: datetime) -> Principal:
        claims = self._tokens.read(token, now=now)
        fresh = claims["fresh_until"]
        return Principal(
            staff_id=UUID(claims["sub"]),
            organiser_id=UUID(claims["org"]),
            session_id=UUID(claims["sid"]),
            role=Role(claims["role"]),
            fresh_until=datetime.fromtimestamp(fresh, tz=UTC) if fresh else None,
        )


@dataclass(frozen=True, slots=True)
class Pass:
    """Proof that the waiting room has let this visitor in to choose places."""

    pass_id: UUID
    event_id: UUID


class Passes:
    def __init__(self, keys: KeyRing) -> None:
        self._tokens = SignedTokens(keys, "waiting-room-pass")

    def issue(self, admitted: Pass, *, now: datetime, lifetime: timedelta) -> str:
        return self._tokens.issue(
            {"sub": str(admitted.pass_id), "event": str(admitted.event_id)},
            now=now,
            lifetime=lifetime,
        )

    def read(self, token: str, *, now: datetime) -> Pass:
        claims = self._tokens.read(token, now=now)
        return Pass(pass_id=UUID(claims["sub"]), event_id=UUID(claims["event"]))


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


def new_refresh_token(organiser_id: UUID) -> str:
    """The organiser's id in front says in whose rows to look for the token. Somebody who changes
    it changes the token's hash too, and finds nothing."""
    return f"{organiser_id.hex}.{_encode(secrets.token_bytes(32))}"


def organiser_in(refresh_token: str) -> UUID:
    try:
        return UUID(hex=refresh_token.partition(".")[0])
    except ValueError:
        raise AuthenticationError("this session is over; sign in again") from None


def hash_token(token: str) -> bytes:
    """Random tokens need no slow hash: there is nothing to guess."""
    return sha256(token.encode()).digest()
