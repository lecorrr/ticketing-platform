"""What happens when more people come than the server can serve.

Kept waiting, all of them would wait until they give up, those who are just paying included. So
a web process works on a limited number of requests at a time, and whoever comes on top of that is
told at once to come back in a few seconds. Those who only look are turned away first: somebody
who has places already is let through while the same number again is in progress."""

import random
from collections.abc import Callable, Coroutine
from http import HTTPStatus
from typing import Any

from fastapi import Request, Response
from fastapi.routing import APIRoute

from ticketing.api.problems import problem
from ticketing.core.errors import BusyError

_COME_BACK_S = (2, 6)


class Gate:
    def __init__(self, most: int) -> None:
        self._most = most
        self.in_progress = 0

    def enter(self, *, only_looking: bool) -> bool:
        if self.in_progress >= (self._most if only_looking else 2 * self._most):
            return False
        self.in_progress += 1
        return True

    def leave(self) -> None:
        self.in_progress -= 1


class Gated(APIRoute):
    """A route behind the gate. A request counts until its answer begins, so whoever follows a
    seat map for an hour does not take up a place for an hour."""

    def get_route_handler(self) -> Callable[[Request], Coroutine[Any, Any, Response]]:
        handle = super().get_route_handler()
        only_looking = self.path.startswith("/v1/events")

        async def unless_crowded(request: Request) -> Response:
            gate: Gate = request.app.state.gate
            if not gate.enter(only_looking=only_looking):
                # Not all at the same moment again.
                wait_s = random.randint(*_COME_BACK_S)  # noqa: S311 - no secret
                return problem(
                    request,
                    HTTPStatus.SERVICE_UNAVAILABLE,
                    BusyError.code,
                    "very many people are here right now",
                    headers={"retry-after": str(wait_s)},
                )
            try:
                return await handle(request)
            finally:
                gate.leave()

        return unless_crowded
