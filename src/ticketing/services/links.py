"""Addresses of the pages people are sent to."""

from uuid import UUID

from ticketing.security.tokens import ObjectTokens


class Links:
    """What opens an order or an account stands behind the '#'. A browser does not send that part
    to any server, so the token ends up in no log and in no Referer header."""

    def __init__(self, public_url: str, order_tokens: ObjectTokens) -> None:
        self._public_url = public_url
        self._order_tokens = order_tokens

    def order(self, order_id: UUID) -> str:
        return f"{self._public_url}/order.html#{order_id}.{self._order_tokens.issue(order_id)}"

    def invitation(self, token: str) -> str:
        return f"{self._public_url}/invitation.html#{token}"
