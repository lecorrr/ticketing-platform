import base64
import binascii

from cryptography.hazmat.primitives.hashes import SHA256
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

from ticketing.core.errors import ConfigError


def decode_key(name: str, text: str) -> bytes:
    try:
        key = base64.b64decode(text + "=" * (-len(text) % 4), altchars=b"-_", validate=True)
    except (binascii.Error, ValueError):
        raise ConfigError(f"{name} is not base64url") from None
    if len(key) != 32:
        raise ConfigError(f"{name} has to be 32 bytes, not {len(key)}")
    return key


class KeyRing:
    """One secret in the settings, and a separate key for each use derived from it. A signature
    made for one purpose is worthless for another."""

    def __init__(self, secret: str) -> None:
        self._root = decode_key("TICKETING_SECRET_KEY", secret)

    def key(self, purpose: str) -> bytes:
        return HKDF(
            algorithm=SHA256(), length=32, salt=None, info=f"ticketing/{purpose}".encode()
        ).derive(self._root)
