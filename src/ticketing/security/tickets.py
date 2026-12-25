from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat

from ticketing.core.tickets import TicketClaim, read_code, write_code
from ticketing.security.keys import decode_key


class TicketSigner:
    """Ed25519. A phone at the door holds only the public key: with it one can check tickets but
    not make them."""

    def __init__(self, private_key: str) -> None:
        self._key = Ed25519PrivateKey.from_private_bytes(
            decode_key("TICKETING_TICKET_KEY", private_key)
        )
        self._public = self._key.public_key()

    @property
    def public_key(self) -> bytes:
        return self._public.public_bytes(Encoding.Raw, PublicFormat.Raw)

    def code(self, claim: TicketClaim) -> str:
        return write_code(claim, self._key.sign(claim.to_bytes()))

    def check(self, code: str) -> TicketClaim | None:
        """The claim in a code we signed; None for anything else."""
        parsed = read_code(code)
        if parsed is None:
            return None
        claim, signature = parsed
        try:
            self._public.verify(signature, claim.to_bytes())
        except InvalidSignature:
            return None
        return claim
