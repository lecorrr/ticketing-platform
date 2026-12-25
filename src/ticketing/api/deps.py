"""What routes ask for: the wired program, and who is calling.

All of it is `async def`, also where nothing is waited for: FastAPI would run a plain function in a
thread, and under load that costs more than the function does.
"""

from typing import Annotated
from uuid import UUID

from fastapi import Depends, Header, Request
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

from ticketing.container import Container
from ticketing.core.access import FRESH_SECOND_FACTOR, Permission, Principal
from ticketing.core.errors import (
    AuthenticationError,
    NotFoundError,
    PermissionDeniedError,
    SecondFactorNeededError,
)

_bearer = HTTPBearer(auto_error=False, description="A staff member's access token")


async def get_container(request: Request) -> Container:
    container: Container = request.app.state.container
    return container


Wired = Annotated[Container, Depends(get_container)]


async def client_address(request: Request) -> str:
    """Who is calling, for limits. uvicorn has already put the address from X-Forwarded-For here
    if, and only if, the request came through a proxy we trust."""
    return request.client.host if request.client else "unknown"


Address = Annotated[str, Depends(client_address)]


async def signed_in(
    container: Wired,
    credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(_bearer)],
) -> Principal:
    if credentials is None:
        raise AuthenticationError("sign in first")
    return container.access_tokens.read(credentials.credentials, now=container.clock())


SignedInStaff = Annotated[Principal, Depends(signed_in)]


class Allowed:
    """The rule of a route: the caller is signed in and their role has this permission.

    A test walks over all routes and reads `permission` from this object, so a route without a
    rule does not get past the pipeline.
    """

    def __init__(self, permission: Permission) -> None:
        self.permission = permission

    async def __call__(self, principal: SignedInStaff, container: Wired) -> Principal:
        if not principal.may(self.permission):
            raise PermissionDeniedError(f"your role does not have {self.permission.value}")
        if self.permission in FRESH_SECOND_FACTOR:
            if not principal.second_factor_fresh(container.clock()):
                raise SecondFactorNeededError("give a code from your authenticator app first")
            await container.sessions.refuse_ended(principal)
        return principal


class OrderOwner:
    """The rule of a buyer's route: the request carries the order's own token. A wrong token and
    an order that does not exist get the same answer."""

    async def __call__(
        self,
        container: Wired,
        order_id: UUID,
        x_order_token: Annotated[str, Header(max_length=100)] = "",
    ) -> UUID:
        if not container.order_tokens.matches(x_order_token, order_id):
            raise NotFoundError("no such order")
        return order_id
