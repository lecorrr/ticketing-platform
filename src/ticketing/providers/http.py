"""Requests to other people's servers: with a deadline, repeated only where that is harmless, and
held back while the other side is down."""

import asyncio
import json
import logging
import random
import time
from collections import deque
from collections.abc import Awaitable, Callable, Iterator
from contextlib import contextmanager
from decimal import Decimal
from typing import Any

import httpx

from ticketing.core.errors import (
    ProviderBusyError,
    ProviderUnavailableError,
    TicketingError,
)
from ticketing.core.retry import backoff
from ticketing.telemetry import Metrics

log = logging.getLogger(__name__)

_TIMEOUT = httpx.Timeout(10, connect=3)
_TRIES = 3


class CircuitBreaker:
    """After `failures` failures in a row, refuses everything for `rest_s` seconds, then lets one
    request through to see. Without it, every worker would sit out the full timeout of a provider
    that is down, and nothing else would get done."""

    def __init__(
        self, *, failures: int = 5, rest_s: float = 20, now: Callable[[], float] = time.monotonic
    ) -> None:
        self._limit = failures
        self._rest_s = rest_s
        self._now = now
        self._failures = 0
        self._closed_again_at: float | None = None

    def lets_through(self) -> bool:
        if self._closed_again_at is None:
            return True
        if self._now() < self._closed_again_at:
            return False
        # This one is the test. Until it has an answer, the others go on waiting.
        self._closed_again_at = self._now() + self._rest_s
        return True

    def succeeded(self) -> None:
        self._failures = 0
        self._closed_again_at = None

    def failed(self) -> None:
        self._failures += 1
        if self._failures >= self._limit:
            self._closed_again_at = self._now() + self._rest_s

    @property
    def is_open(self) -> bool:
        return self._closed_again_at is not None


class Pace:
    """Keeps to a provider's limit: at most `most` requests in any `within_s` seconds. It counts
    what this process sends, so the work for such a provider belongs into one process."""

    def __init__(
        self,
        most: int,
        within_s: float,
        *,
        now: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ) -> None:
        self._within_s = within_s
        self._now = now
        self._sleep = sleep
        self._sent: deque[float] = deque(maxlen=most)
        self._turn = asyncio.Lock()

    async def wait(self) -> None:
        async with self._turn:
            if len(self._sent) == self._sent.maxlen:
                wait_s = self._sent[0] + self._within_s - self._now()
                if wait_s > 0:
                    await self._sleep(wait_s)
            self._sent.append(self._now())


class ProviderHttp:
    def __init__(
        self,
        name: str,
        client: httpx.AsyncClient,
        metrics: Metrics,
        *,
        breaker: CircuitBreaker | None = None,
        pace: Pace | None = None,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ) -> None:
        self._name = name
        self._client = client
        self._metrics = metrics
        self._breaker = breaker or CircuitBreaker()
        self._pace = pace
        self._sleep = sleep

    async def request(
        self, operation: str, method: str, url: str, *, repeatable: bool, **options: Any
    ) -> httpx.Response:
        """An answer below 500, whatever it says; the caller knows what its errors mean.

        `repeatable` is for requests that only ask. One that moves money is sent again only if it
        certainly never left this machine; otherwise the caller has to find out what became of it.
        """
        for attempt in range(1, _TRIES + 1):
            if not self._breaker.lets_through():
                raise ProviderUnavailableError(f"{self._name} keeps failing; not asking it now")
            if self._pace is not None:
                await self._pace.wait()
            gave_up: type[ProviderUnavailableError] = ProviderUnavailableError
            try:
                response = await self._send(operation, method, url, options)
            except httpx.TransportError as error:
                again = repeatable or isinstance(error, httpx.ConnectError | httpx.ConnectTimeout)
                problem = type(error).__name__
            else:
                if response.status_code < 500 and response.status_code != 429:
                    return response
                again = repeatable
                problem = f"HTTP {response.status_code}"
                if response.status_code == 429:
                    again, gave_up = True, ProviderBusyError
            log.warning(
                "a provider did not answer",
                extra={"provider": self._name, "operation": operation, "problem": problem},
            )
            if not again or attempt == _TRIES:
                raise gave_up(f"{self._name}, {operation}: {problem}")
            # Jitter, not secrets.
            wait = backoff(attempt, first_s=0.3, longest_s=3, jitter=random.random)
            await self._sleep(wait.total_seconds())
        raise AssertionError("unreachable")

    async def _send(
        self, operation: str, method: str, url: str, options: dict[str, Any]
    ) -> httpx.Response:
        started = time.perf_counter()
        result = "failed"
        try:
            response = await self._client.request(method, url, timeout=_TIMEOUT, **options)
            result = f"{response.status_code // 100}xx"
        finally:
            if result in {"failed", "5xx"}:
                self._breaker.failed()
            else:
                self._breaker.succeeded()
            self._metrics.circuit_open.labels(self._name).set(self._breaker.is_open)
            self._metrics.provider_seconds.labels(self._name, operation, result).observe(
                time.perf_counter() - started
            )
        return response


@contextmanager
def understanding(
    provider: str, error: type[TicketingError] = ProviderUnavailableError
) -> Iterator[None]:
    """Around code that takes an answer apart. What it lacks, or says in another way than its
    documentation, is the provider's error and not a crash of ours."""
    try:
        yield
    except (KeyError, TypeError, ValueError, AttributeError) as problem:
        raise error(f"{provider} said something unexpected: {problem!r}") from problem


def read_json(response: httpx.Response, provider: str) -> dict[str, Any]:
    """The JSON object in an answer. Its fractions stay exact, as decimals: they are money."""
    try:
        content = json.loads(response.content, parse_float=Decimal)
    except ValueError as error:
        raise ProviderUnavailableError(f"{provider} answered with something else") from error
    if not isinstance(content, dict):
        raise ProviderUnavailableError(f"{provider} answered with something else")
    return content
