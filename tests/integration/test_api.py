"""What holds for every route: limits on size, errors that give nothing away, and what the program
does while something it needs is gone."""

import asyncpg
import httpx
import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError

from tests.support.settings import DATABASE
from ticketing.container import Container


async def test_a_wrong_request_is_told_what_is_wrong_and_not_what_it_sent(
    api: httpx.AsyncClient,
) -> None:
    answer = await api.post("/v1/staff/sign-in", json={"email": "x", "password": ["my secret"]})
    assert (answer.status_code, answer.json()["code"]) == (422, "invalid_request")
    assert "my secret" not in answer.text
    assert {field["where"] for field in answer.json()["fields"]} == {"body.email", "body.password"}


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
