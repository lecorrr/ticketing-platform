"""One-time codes from an authenticator app: RFC 6238 with SHA-1, 6 digits and 30 seconds, the only
settings every app supports."""

import base64
import hmac
import secrets
import struct
from datetime import datetime
from hashlib import sha1, sha256
from urllib.parse import quote, urlencode

STEP_S = 30
_DIGITS = 6
_RECOVERY_CODES = 10


def new_secret() -> bytes:
    return secrets.token_bytes(20)


def code_at(secret: bytes, step: int) -> str:
    digest = hmac.digest(secret, struct.pack(">Q", step), sha1)
    offset = digest[-1] & 0x0F
    number = struct.unpack(">I", digest[offset : offset + 4])[0] & 0x7FFFFFFF
    return f"{number % 10**_DIGITS:0{_DIGITS}d}"


def step_of(code: str, secret: bytes, *, now: datetime, after_step: int | None) -> int | None:
    """The time step a code belongs to, or None if it is wrong, too old or already used.

    One step either way is allowed for clocks that differ. Steps up to `after_step` are spent, so
    a code read over somebody's shoulder does not work a second time.
    """
    current = int(now.timestamp()) // STEP_S
    for step in (current, current - 1, current + 1):
        if hmac.compare_digest(code_at(secret, step).encode(), code.encode()):
            return step if after_step is None or step > after_step else None
    return None


def setup_link(secret: bytes, *, account: str, issuer: str) -> str:
    """What the authenticator app reads from the QR."""
    label = quote(f"{issuer}:{account}")
    key = base64.b32encode(secret).decode().rstrip("=")
    return f"otpauth://totp/{label}?" + urlencode({"secret": key, "issuer": issuer})


def new_recovery_codes() -> list[str]:
    """Fifty random bits each, for the day the phone is lost."""
    return [
        "-".join(base64.b32encode(secrets.token_bytes(4)).decode()[:5].lower() for _ in range(2))
        for _ in range(_RECOVERY_CODES)
    ]


def hash_recovery_code(code: str) -> bytes:
    """They are random, so unlike a password they need no slow hash."""
    return sha256(code.strip().lower().replace(" ", "").encode()).digest()
