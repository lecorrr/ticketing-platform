import secrets

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

_NONCE_BYTES = 12


class SecretBox:
    """AES-256-GCM for the few fields that would do harm in a stolen backup."""

    def __init__(self, key: bytes) -> None:
        self._cipher = AESGCM(key)

    def seal(self, plain: bytes, *, belongs_to: str) -> bytes:
        """`belongs_to` is not stored. Opening with another value fails, so nobody can move one
        person's secret into another person's row."""
        nonce = secrets.token_bytes(_NONCE_BYTES)
        return nonce + self._cipher.encrypt(nonce, plain, belongs_to.encode())

    def open(self, sealed: bytes, *, belongs_to: str) -> bytes:
        try:
            return self._cipher.decrypt(
                sealed[:_NONCE_BYTES], sealed[_NONCE_BYTES:], belongs_to.encode()
            )
        except InvalidTag as error:
            raise RuntimeError("a sealed field was damaged or sealed with another key") from error
