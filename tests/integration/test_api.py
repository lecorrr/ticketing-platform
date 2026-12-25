"""What holds for every route: limits on size, errors that give nothing away, and what the program
does while something it needs is gone."""

from uuid import uuid4

import asyncpg
import httpx
import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError

from tests.support.settings import DATABASE
from ticketing.api.app import create_app
from ticketing.container import Container
from ticketing.core.errors import UnavailableError
from ticketing.db.session import Database


async def test_every_answer_says_how_a_browser_should_treat_it(api: httpx.AsyncClient) -> None:
    answer = await api.get("/v1/events", headers={"x-request-id": "from-the-proxy-1"})
    assert answer.headers["x-request-id"] == "from-the-proxy-1"
    assert answer.headers["x-content-type-options"] == "nosniff"
    assert "default-src 'none'" in answer.headers["content-security-policy"]
    odd = await api.get("/v1/events", headers={"x-request-id": 'a"\n{'.replace("\n", "")})
    assert odd.headers["x-request-id"] != 'a"{', "a made-up id would end up in the logs"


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
