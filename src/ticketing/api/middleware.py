"""What every request goes through. Plain ASGI and not Starlette's BaseHTTPMiddleware, which would
stand between a seat map's live stream and the browser."""

import contextlib
import logging
import re
import time
from uuid import uuid4

from starlette.datastructures import Headers, MutableHeaders
from starlette.requests import ClientDisconnect, Request
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from ticketing.api import problems
from ticketing.telemetry import Metrics

log = logging.getLogger("ticketing.access")

_REQUEST_ID = re.compile(r"^[A-Za-z0-9._-]{8,64}$")
_SECURITY_HEADERS = {
    "x-content-type-options": "nosniff",
    "referrer-policy": "no-referrer",
    # The API serves data and no pages, so a browser that opens an answer may do nothing with it.
    "content-security-policy": "default-src 'none'; frame-ancestors 'none'",
    "strict-transport-security": "max-age=31536000; includeSubDomains",
}
_QUIET = frozenset({"/health/live", "/health/ready"})
# There is no such status; nginx made it up for the same thing. Nobody receives it.
_HUNG_UP = 499


class RequestContext:
    """Names the request, times it, and adds the headers every answer carries. The outermost
    layer, so it also answers when something breaks."""

    def __init__(self, app: ASGIApp, metrics: Metrics) -> None:
        self._app = app
        self._metrics = metrics

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self._app(scope, receive, send)
            return
        given = Headers(scope=scope).get("x-request-id", "")
        request_id = given if _REQUEST_ID.match(given) else uuid4().hex
        scope.setdefault("state", {})["request_id"] = request_id
        started = time.perf_counter()
        status = 0
        hung_up = False

        async def listen() -> Message:
            nonlocal hung_up
            message = await receive()
            hung_up = message["type"] == "http.disconnect"
            return message

        async def send_with_headers(message: Message) -> None:
            nonlocal status
            if hung_up and status in {0, _HUNG_UP}:
                status = _HUNG_UP
                return
            if message["type"] == "http.response.start":
                status = message["status"]
                headers = MutableHeaders(scope=message)
                headers["x-request-id"] = request_id
                for name, value in _SECURITY_HEADERS.items():
                    headers.setdefault(name, value)
                headers.setdefault("cache-control", "no-store")
            await send(message)

        try:
            await self._app(scope, listen, send_with_headers)
        except ClientDisconnect:
            status = status or _HUNG_UP
        except Exception as error:
            if status:
                raise  # too late for another answer; the server breaks the connection off
            answer = await problems.unexpected(Request(scope), error)
            await answer(scope, receive, send_with_headers)
        finally:
            self._note(scope, request_id, status, time.perf_counter() - started)

    def _note(self, scope: Scope, request_id: str, status: int, took_s: float) -> None:
        # The template and not the address: the address holds ids, and each would be a new label.
        route = getattr(scope.get("route"), "path", "none")
        self._metrics.request_seconds.labels(scope["method"], route, str(status)).observe(took_s)
        if scope["path"] in _QUIET and status < 400:
            return
        log.info(
            "request",
            extra={
                "request_id": request_id,
                "method": scope["method"],
                "route": route,
                "status": status,
                "took_ms": round(took_s * 1000, 1),
            },
        )


class BodyLimit:
    """Refuses a body that is too large, by its header or, if that lies, while reading it."""

    def __init__(self, app: ASGIApp, *, max_bytes: int) -> None:
        self._app = app
        self._max_bytes = max_bytes

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self._app(scope, receive, send)
            return
        declared = Headers(scope=scope).get("content-length", "0")
        if not declared.isdigit() or int(declared) > self._max_bytes:
            await _too_large(send)
            return
        seen = 0

        async def limited() -> Message:
            nonlocal seen
            message = await receive()
            seen += len(message.get("body", b""))
            if seen > self._max_bytes:
                raise BodyTooLargeError
            return message

        async def unless_too_large(message: Message) -> None:
            # FastAPI makes a "bad request" of whatever goes wrong while it reads a body.
            if seen <= self._max_bytes:
                await send(message)

        with contextlib.suppress(BodyTooLargeError):
            await self._app(scope, limited, unless_too_large)
        if seen > self._max_bytes:
            await _too_large(send)


class BodyTooLargeError(Exception):
    pass


async def _too_large(send: Send) -> None:
    body = b'{"type":"about:blank","title":"Content Too Large","status":413,"code":"too_large"}'
    await send(
        {
            "type": "http.response.start",
            "status": 413,
            "headers": [
                (b"content-type", b"application/problem+json"),
                (b"content-length", str(len(body)).encode()),
            ],
        }
    )
    await send({"type": "http.response.body", "body": body})
