"""What holds for every route: limits on size, errors that give nothing away, and what the program
does while something it needs is gone."""

import asyncio
from collections.abc import AsyncIterator, Iterator
from inspect import iscoroutinefunction
from uuid import uuid4

import asyncpg
import httpx
import pytest
from fastapi.dependencies.models import Dependant
from fastapi.routing import APIRoute
from redis.exceptions import ConnectionError as RedisConnectionError
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError
from starlette.types import Message

from tests.support.people import Organiser
from tests.support.settings import DATABASE
from tests.support.shows import order, put_on
from ticketing.api.app import ROUTERS, create_app
from ticketing.api.gate import Gate, Gated
from ticketing.container import Container
from ticketing.core.errors import NotFoundError, UnavailableError
from ticketing.db.session import Database

BIG = 600 * 1024


async def test_every_answer_says_how_a_browser_should_treat_it(api: httpx.AsyncClient) -> None:
    answer = await api.get("/v1/events", headers={"x-request-id": "from-the-proxy-1"})
    assert answer.headers["x-request-id"] == "from-the-proxy-1"
    assert answer.headers["x-content-type-options"] == "nosniff"
    assert "default-src 'none'" in answer.headers["content-security-policy"]
    odd = await api.get("/v1/events", headers={"x-request-id": 'a"\n{'.replace("\n", "")})
    assert odd.headers["x-request-id"] != 'a"{', "a made-up id would end up in the logs"


@pytest.mark.parametrize("method", ["POST", "PUT"])
async def test_a_body_that_is_too_large_is_not_read(api: httpx.AsyncClient, method: str) -> None:
    answer = await api.request(method, f"/v1/events/{uuid4()}/orders", content=b" " * BIG)
    assert (answer.status_code, answer.json()["code"]) == (413, "too_large")


async def test_a_body_that_hides_its_size_is_not_read_to_the_end(api: httpx.AsyncClient) -> None:
    sent = 0

    async def endless() -> AsyncIterator[bytes]:
        nonlocal sent
        while sent < 100 * BIG:
            sent += 64 * 1024
            yield b" " * 64 * 1024

    for path in ("/v1/staff/sign-in", "/v1/callbacks/liqpay"):
        sent = 0
        answer = await api.post(path, content=endless())
        assert (answer.status_code, answer.json()["code"]) == (413, "too_large")


async def test_a_wrong_request_is_told_what_is_wrong_and_not_what_it_sent(
    api: httpx.AsyncClient,
) -> None:
    answer = await api.post("/v1/staff/sign-in", json={"email": "x", "password": ["my secret"]})
    assert (answer.status_code, answer.json()["code"]) == (422, "invalid_request")
    assert "my secret" not in answer.text
    assert {field["where"] for field in answer.json()["fields"]} == {"body.email", "body.password"}


async def test_an_unexpected_error_gives_nothing_away(
    api: httpx.AsyncClient, web: Container, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def broken(*_: object, **__: object) -> None:
        raise RuntimeError("password=hunter2 at 10.0.0.5")

    monkeypatch.setattr(web.catalogue, "event", broken)
    answer = await api.get(f"/v1/events/{uuid4()}")
    assert (answer.status_code, answer.json()["code"]) == (500, "internal")
    assert "hunter2" not in answer.text
    assert answer.json()["request_id"] == answer.headers["x-request-id"]
    assert answer.headers["x-content-type-options"] == "nosniff"


def test_no_route_does_part_of_its_work_in_a_thread() -> None:
    """FastAPI hands whatever is written as `def` to a pool of forty threads. Under load the
    requests then wait for a thread, and the threads for the interpreter."""

    def in_a_thread(call: object) -> bool:
        return not (iscoroutinefunction(call) or iscoroutinefunction(getattr(call, "__call__")))  # noqa: B004, B009

    def calls(dependant: Dependant) -> Iterator[object]:
        yield dependant.call
        for one in dependant.dependencies:
            yield from calls(one)

    routes = [route for router in ROUTERS for route in router.routes]
    assert len(routes) > 30
    assert not {
        call
        for route in routes
        if isinstance(route, APIRoute)
        for call in calls(route.dependant)
        if in_a_thread(call)
    }


def test_every_route_counts_except_those_for_machines() -> None:
    ungated = {
        route.path
        for router in ROUTERS
        for route in router.routes
        if isinstance(route, APIRoute) and not isinstance(route, Gated)
    }
    assert ungated == {"/health/live", "/health/ready", "/v1/callbacks/{provider}"}


async def test_too_many_at_once_are_told_to_come_back(
    web: Container, monkeypatch: pytest.MonkeyPatch
) -> None:
    """With room for two: the third who looks around is turned away, somebody with an order is
    not, and as soon as the answers are out there is room again."""
    app = create_app(lambda: web)
    app.state.gate = gate = Gate(2)
    both_there, go_on = asyncio.Barrier(3), asyncio.Event()

    async def slow(*_: object, **__: object) -> None:
        await both_there.wait()
        await go_on.wait()
        raise NotFoundError("no such event")

    monkeypatch.setattr(web.catalogue, "event", slow)
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as api:
        looking = [asyncio.create_task(api.get(f"/v1/events/{uuid4()}")) for _ in range(2)]
        await both_there.wait()
        assert gate.in_progress == 2
        turned_away = await api.get("/v1/events")
        assert (turned_away.status_code, turned_away.json()["code"]) == (503, "busy")
        assert 2 <= int(turned_away.headers["retry-after"]) <= 6
        buying = await api.get(f"/v1/orders/{uuid4()}", headers={"x-order-token": "x"})
        assert buying.status_code == 404
        assert (await api.post("/v1/callbacks/liqpay", data={})).status_code == 401
        go_on.set()
        assert {answer.status_code for answer in await asyncio.gather(*looking)} == {404}
        assert gate.in_progress == 0
        assert (await api.get("/v1/events")).status_code == 200


async def test_an_outage_is_noted_in_one_line(
    api: httpx.AsyncClient,
    web: Container,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """It comes many times a second then, when there is no time to spare for long reports."""

    async def busy(*_: object, **__: object) -> None:
        raise UnavailableError("the database does not answer") from TimeoutError("30 of 30 taken")

    monkeypatch.setattr(web.catalogue, "event", busy)
    assert (await api.get(f"/v1/events/{uuid4()}")).status_code == 503
    [noted] = [record for record in caplog.records if record.levelname == "WARNING"]
    assert noted.exc_info is None
    assert vars(noted)["cause"] == "TimeoutError('30 of 30 taken')"


async def test_too_few_connections_for_everybody_is_no_outage(
    web: Container, caplog: pytest.LogCaptureFixture
) -> None:
    """The database is fine. Whoever waited in vain for a connection comes back in a moment, and
    nobody is sent to look for a fault in PostgreSQL."""
    url = str(web.settings.database_url)
    narrow = Container(web.settings)
    narrow.database = Database(url, pool_size=1, connection_wait_s=0.01)
    transport = httpx.ASGITransport(app=create_app(lambda: narrow))
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as api:
        async with narrow.database.as_nobody() as session:
            await session.scalar(text("SELECT 1"))
            turned_away = await api.get("/v1/events")
        assert (turned_away.status_code, turned_away.json()["code"]) == (503, "busy")
        assert turned_away.headers["retry-after"] == "3"
        assert (await api.get("/v1/events")).status_code == 200
    assert not [record for record in caplog.records if record.levelname == "WARNING"]
    await narrow.close()


async def test_what_buyers_sent_does_not_get_into_the_log_with_an_error(web: Container) -> None:
    with pytest.raises(DBAPIError) as raised:
        async with web.database.as_nobody() as session:
            await session.execute(
                text("SELECT 1 / length(:nothing), :email"), {"nothing": "", "email": "lesya@x.ua"}
            )
    assert "division by zero" in str(raised.value)
    assert "lesya@x.ua" not in str(raised.value)


@pytest.mark.parametrize("path", ["/v1/callbacks/liqpay", "/v1/staff/sign-in"])
async def test_a_visitor_who_hangs_up_is_not_an_error_of_ours(
    web: Container, caplog: pytest.LogCaptureFixture, path: str
) -> None:
    async def hung_up() -> Message:
        return {"type": "http.disconnect"}

    async def send(message: Message) -> None:
        answers.append(message)

    caplog.set_level("INFO")
    answers: list[Message] = []
    scope = {
        "type": "http",
        "method": "POST",
        "path": path,
        "raw_path": path.encode(),
        "query_string": b"",
        "headers": [(b"content-type", b"application/json"), (b"content-length", b"50")],
        "client": ("203.0.113.7", 1234),
        "server": ("test", 80),
        "scheme": "http",
    }
    await create_app(lambda: web)(scope, hung_up, send)
    assert answers == [], "nobody is there to read an answer"
    [noted] = [record for record in caplog.records if record.message == "request"]
    assert vars(noted)["status"] == 499
    assert not [record for record in caplog.records if record.levelname != "INFO"]


async def test_connections_that_the_database_closed_are_replaced(
    api: httpx.AsyncClient, superuser: asyncpg.Connection
) -> None:
    """What a restart of PostgreSQL looks like from here. One request notices, the next is fine."""
    assert (await api.get("/health/ready")).status_code == 200
    await superuser.execute(
        "SELECT pg_terminate_backend(pid) FROM pg_stat_activity"
        " WHERE datname = $1 AND usename = 'ticketing_api'",
        DATABASE,
    )
    first = await api.get("/health/ready")
    assert first.status_code in {200, 503}
    if first.status_code == 503:
        assert first.json()["code"] == "try_again"
        assert first.headers["retry-after"] == "3"
    assert (await api.get("/health/ready")).status_code == 200


async def test_without_redis_people_still_browse_and_nobody_gets_past_a_limit(
    organiser: Organiser, api: httpx.AsyncClient, web: Container, monkeypatch: pytest.MonkeyPatch
) -> None:
    show = await put_on(organiser)

    async def gone(*_: object, **__: object) -> None:
        raise RedisConnectionError("gone")

    monkeypatch.setattr(web.redis.connection_pool, "get_connection", gone)
    assert (await api.get("/health/ready")).json() == {"status": "ok", "redis": "down"}
    for path in ("", "/map", "/availability"):
        assert (await api.get(f"/v1/events/{show.id}{path}")).status_code == 200
    refused = await order(api, show, places=[1])
    assert (refused.status_code, refused.json()["code"]) == (503, "try_again")
    sign_in = await api.post("/v1/staff/sign-in", json={"email": "a@example.com", "password": "x"})
    assert sign_in.status_code == 503, "guessing passwords has no limit without Redis"


async def test_a_slot_that_cannot_be_given_back_does_not_spoil_the_order(
    organiser: Organiser, api: httpx.AsyncClient, web: Container, monkeypatch: pytest.MonkeyPatch
) -> None:
    show = await put_on(organiser, waiting_room=True)
    visitor = (await api.post(f"/v1/events/{show.id}/queue")).json()["visitor"]
    turn = (await api.get(f"/v1/events/{show.id}/queue/{visitor}")).json()

    async def gone(_: object) -> None:
        raise UnavailableError("Redis went away just now")

    monkeypatch.setattr(web.waiting, "leave", gone)
    made = await order(api, show, places=[1], visitor_pass=turn["visitor_pass"])
    assert made.status_code == 201
