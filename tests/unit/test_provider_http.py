"""Asking other people's servers: what is asked again, what is not, and when to leave them be."""

import asyncio
from collections.abc import Callable

import httpx
import pytest

from ticketing.core.errors import (
    ProviderBusyError,
    ProviderRejectedError,
    ProviderUnavailableError,
)
from ticketing.providers.http import (
    CircuitBreaker,
    Pace,
    ProviderHttp,
    read_json,
    understanding,
)
from ticketing.telemetry import Metrics

URL = "http://provider.test/thing"


class Server:
    """Answers with what it was given, one thing after the other, and the last for ever."""

    def __init__(self, *answers: int | type[httpx.TransportError]) -> None:
        self.answers = list(answers)
        self.asked = 0

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.asked += 1
        answer = self.answers.pop(0) if len(self.answers) > 1 else self.answers[0]
        if isinstance(answer, int):
            return httpx.Response(answer, json={"code": answer})
        raise answer("as the test wants it", request=request)


class Time:
    def __init__(self) -> None:
        self.now = 0.0
        self.pauses: list[float] = []

    async def sleep(self, seconds: float) -> None:
        self.pauses.append(seconds)
        self.now += seconds


def client(
    server: Server, time: Time, breaker: CircuitBreaker | None = None, pace: Pace | None = None
) -> ProviderHttp:
    return ProviderHttp(
        "test",
        httpx.AsyncClient(transport=httpx.MockTransport(server)),
        Metrics(),
        breaker=breaker or CircuitBreaker(now=lambda: time.now),
        pace=pace,
        sleep=time.sleep,
    )


async def test_a_question_is_asked_again() -> None:
    server, time = Server(503, httpx.ReadTimeout, 200), Time()
    answer = await client(server, time).request("ask", "GET", URL, repeatable=True)
    assert (answer.status_code, server.asked) == (200, 3)
    assert 0.15 <= time.pauses[0] <= 0.3
    assert 0.3 <= time.pauses[1] <= 0.6


async def test_requests_keep_to_the_limit_of_a_provider() -> None:
    server, time = Server(200), Time()
    asking = client(server, time, pace=Pace(3, 10, now=lambda: time.now, sleep=time.sleep))
    for number in range(7):
        time.now += 1 if number == 1 else 0
        await asking.request("ask", "GET", URL, repeatable=True)
    # Three at once, a second apart; the fourth ten seconds after the first, and so on.
    assert time.pauses == [9, 1, 9]
    assert (server.asked, time.now) == (7, 20)


async def test_asking_again_and_asking_at_once_count_as_well() -> None:
    server, time = Server(503, 200), Time()
    asking = client(server, time, pace=Pace(1, 10, now=lambda: time.now, sleep=time.sleep))
    questions = [asking.request("ask", "GET", URL, repeatable=True) for _ in range(3)]
    await asyncio.gather(*questions)
    assert (server.asked, time.now) == (4, 30)


@pytest.mark.parametrize("trouble", [500, 502, httpx.ReadTimeout, httpx.RemoteProtocolError])
async def test_what_may_have_moved_money_is_not_sent_again(
    trouble: int | type[httpx.TransportError],
) -> None:
    server, time = Server(trouble), Time()
    with pytest.raises(ProviderUnavailableError, match="test, refund: "):
        await client(server, time).request("refund", "POST", URL, repeatable=False)
    assert server.asked == 1


@pytest.mark.parametrize("trouble", [429, httpx.ConnectError, httpx.ConnectTimeout])
async def test_unless_it_certainly_did_not_arrive(
    trouble: int | type[httpx.TransportError],
) -> None:
    server, time = Server(trouble, 200), Time()
    await client(server, time).request("refund", "POST", URL, repeatable=False)
    assert server.asked == 2


async def test_a_provider_that_wants_fewer_requests_is_not_one_that_is_down() -> None:
    server, time = Server(429, 429, 429), Time()
    with pytest.raises(ProviderBusyError, match="test, ask: HTTP 429"):
        await client(server, time).request("ask", "GET", URL, repeatable=True)
    assert server.asked == 3


async def test_a_no_is_an_answer() -> None:
    server, time = Server(400), Time()
    answer = await client(server, time).request("ask", "GET", URL, repeatable=True)
    assert (answer.status_code, server.asked) == (400, 1)


async def test_a_provider_that_is_down_is_left_alone_for_a_while() -> None:
    server, time = Server(503), Time()
    breaker = CircuitBreaker(failures=5, rest_s=20, now=lambda: time.now)
    http = client(server, time, breaker)
    for _ in range(2):
        with pytest.raises(ProviderUnavailableError):
            await http.request("ask", "GET", URL, repeatable=True)
    assert (server.asked, breaker.is_open) == (5, True)

    with pytest.raises(ProviderUnavailableError, match="keeps failing; not asking it now"):
        await http.request("ask", "GET", URL, repeatable=True)
    assert server.asked == 5, "it was asked all the same"

    time.now += 20
    assert breaker.lets_through()
    assert not breaker.lets_through(), "one is enough to see whether it is back"
    breaker.failed()
    assert not breaker.lets_through()

    time.now += 20
    server.answers = [200]
    await http.request("ask", "GET", URL, repeatable=True)
    assert not breaker.is_open


@pytest.mark.parametrize("body", [b"", b"<html>", b"[]", b'"text"', b"\xff"])
def test_an_answer_that_is_not_an_object_is_no_answer(body: bytes) -> None:
    with pytest.raises(ProviderUnavailableError, match="Bank answered with something else"):
        read_json(httpx.Response(200, content=body), "Bank")


def test_fractions_stay_exact() -> None:
    answer = read_json(httpx.Response(200, content=b'{"amount": 0.1}'), "Bank")
    assert str(answer["amount"]) == "0.1"


@pytest.mark.parametrize(
    "take_apart",
    [lambda: {}["key"], lambda: int("x"), lambda: int(None), lambda: None.get("x")],  # type: ignore[call-overload,index,attr-defined]
)
def test_an_answer_unlike_the_documentation_is_the_providers_error(
    take_apart: Callable[[], object],
) -> None:
    with (
        pytest.raises(ProviderRejectedError, match="Bank said something unexpected"),
        understanding("Bank", ProviderRejectedError),
    ):
        take_apart()
