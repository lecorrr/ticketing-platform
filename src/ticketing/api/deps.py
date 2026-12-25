"""What routes ask for: the wired program, and who is calling.

All of it is `async def`, also where nothing is waited for: FastAPI would run a plain function in a
thread, and under load that costs more than the function does.
"""

from typing import Annotated

from fastapi import Depends, Request
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

from ticketing.container import Container
from ticketing.core.access import Principal
from ticketing.core.errors import (
    AuthenticationError,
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
