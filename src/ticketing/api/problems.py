"""Every error the API answers with, as RFC 9457 problem details."""

import logging
from collections.abc import Mapping
from http import HTTPStatus
from typing import Any

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException

from ticketing.core import errors
from ticketing.db.session import is_outage

log = logging.getLogger(__name__)

# The first match counts, so a subclass comes before its parent.
_STATUS: tuple[tuple[type[errors.TicketingError], HTTPStatus], ...] = (
    (errors.InvalidRequestError, HTTPStatus.UNPROCESSABLE_ENTITY),
    (errors.AuthenticationError, HTTPStatus.UNAUTHORIZED),
    (errors.PermissionDeniedError, HTTPStatus.FORBIDDEN),
    (errors.NotFoundError, HTTPStatus.NOT_FOUND),
    (errors.ConflictError, HTTPStatus.CONFLICT),
    (errors.TooManyRequestsError, HTTPStatus.TOO_MANY_REQUESTS),
    (errors.UnavailableError, HTTPStatus.SERVICE_UNAVAILABLE),
    (errors.ProviderRejectedError, HTTPStatus.BAD_GATEWAY),
)
_RETRY_AFTER_S = 3


def problem(
    request: Request,
    status: HTTPStatus,
    code: str,
    detail: str,
    *,
    headers: Mapping[str, str] | None = None,
    **more: Any,
) -> JSONResponse:
    return JSONResponse(
        {
            "type": "about:blank",
            "title": status.phrase,
            "status": status.value,
            "code": code,
            "detail": detail,
            "request_id": getattr(request.state, "request_id", None),
            **more,
        },
        status_code=status,
        headers=dict(headers or {}),
        media_type="application/problem+json",
    )


async def _ours(request: Request, error: Exception) -> JSONResponse:
    assert isinstance(error, errors.TicketingError)  # noqa: S101 - registered for this type
    status = next(
        (status for kind, status in _STATUS if isinstance(error, kind)),
        HTTPStatus.INTERNAL_SERVER_ERROR,
    )
    headers: dict[str, str] = {}
    more: dict[str, Any] = {}
    detail = str(error)
    if isinstance(error, errors.AuthenticationError):
        headers["www-authenticate"] = "Bearer"
    elif isinstance(error, errors.TooManyRequestsError):
        headers["retry-after"] = str(error.retry_after_s)
    elif isinstance(error, errors.UnavailableError):
        headers["retry-after"] = str(_RETRY_AFTER_S)
        # Without the stack: when this happens it happens to every request, and formatting them
        # would take the time that the next ones need.
        if isinstance(error, errors.BusyError):
            log.info("busy", extra={"problem": detail})
        else:
            log.warning("a dependency is down", extra={"problem": detail, "cause": _cause(error)})
    elif isinstance(error, errors.PlacesTakenError):
        more["places"] = list(error.places)
    if status is HTTPStatus.INTERNAL_SERVER_ERROR:
        log.error("unexpected error", exc_info=error)
        detail = "something went wrong on our side"
    return problem(request, status, error.code, detail, headers=headers, **more)


def _cause(error: BaseException) -> str:
    return repr(error.__cause__)[:300]


async def _malformed(request: Request, error: Exception) -> JSONResponse:
    assert isinstance(error, RequestValidationError)  # noqa: S101
    # Where and why, without repeating what was sent: it can hold a password.
    fields = [
        {"where": ".".join(map(str, item["loc"])), "problem": item["msg"]}
        for item in error.errors()
    ]
    return problem(
        request,
        HTTPStatus.UNPROCESSABLE_ENTITY,
        "invalid_request",
        "the request does not have the expected form",
        fields=fields,
    )


async def _http(request: Request, error: Exception) -> JSONResponse:
    assert isinstance(error, HTTPException)  # noqa: S101
    status = HTTPStatus(error.status_code)
    code = status.phrase.lower().replace(" ", "_")
    return problem(request, status, code, str(error.detail), headers=error.headers)


async def unexpected(request: Request, error: Exception) -> JSONResponse:
    """For what nothing else has an answer for. The middleware calls this, because Starlette would
    send such an answer past it, without the request's id and the security headers."""
    if isinstance(error, OSError) or (hasattr(error, "orig") and is_outage(error)):  # type: ignore[arg-type]
        outage = errors.UnavailableError("a dependency does not answer")
        outage.__cause__ = error
        return await _ours(request, outage)
    log.error("unexpected error", exc_info=error)
    return problem(
        request,
        HTTPStatus.INTERNAL_SERVER_ERROR,
        "internal",
        "something went wrong on our side",
    )


def install(app: FastAPI) -> None:
    app.add_exception_handler(errors.TicketingError, _ours)
    app.add_exception_handler(RequestValidationError, _malformed)
    app.add_exception_handler(HTTPException, _http)
