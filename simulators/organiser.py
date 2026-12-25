"""An organiser who uses the API from the outside, the way a program of theirs would. The demo,
the load test and the end-to-end tests put events on with it."""

import base64
import hashlib
import hmac
import struct


def one_time_code(secret: str, at: float) -> str:
    """RFC 6238, as the app on a phone does it. Written out here and not taken from the program,
    so the two check each other."""
    key = base64.b32decode(secret + "=" * (-len(secret) % 8))
    digest = hmac.new(key, struct.pack(">Q", int(at) // 30), hashlib.sha1).digest()
    start = digest[-1] & 15
    number = int.from_bytes(digest[start : start + 4]) & 0x7FFFFFFF
    return f"{number % 1_000_000:06d}"
