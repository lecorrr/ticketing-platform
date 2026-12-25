"""What visitors notice when the web process they talk to is told to stop: nothing."""

import asyncio
import signal
import time
from collections.abc import AsyncIterator
from uuid import uuid4

import httpx
import pytest

from tests.integration.conftest import SERVICES
from tests.support.people import Organiser
from tests.support.processes import Processes
from tests.support.settings import DATABASE
from tests.support.shows import put_on
from ticketing.commands import LEAVING_S


@pytest.fixture
async def running(migrated: str) -> AsyncIterator[Processes]:
    with Processes(database=DATABASE, services=SERVICES) as processes:
        processes.start("api")
        await processes.wait_for("api", "/health/ready")
        yield processes


async def test_a_web_process_leaves_without_dropping_anybody(
    running: Processes, organiser: Organiser
) -> None:
    event = (await put_on(organiser)).id
    address = f"http://127.0.0.1:{running.ports['api']}"
    async with (
        httpx.AsyncClient(base_url=address) as visitor,
        httpx.AsyncClient(base_url=address, timeout=30) as watcher,
        watcher.stream("GET", f"/v1/events/{event}/live") as live,
    ):
        lines = live.aiter_lines()
        await anext(lines)
        before = await visitor.get(f"/v1/events/{event}")
        assert "connection" not in before.headers

        stopped = asyncio.create_task(asyncio.to_thread(running.stop, "api"))
        told_at = time.monotonic()
        closing = 0
        while time.monotonic() - told_at < LEAVING_S - 0.5:
            answer = await visitor.get(f"/v1/events/{uuid4()}")
            assert answer.status_code == 404
            closing += answer.headers.get("connection") == "close"
            await asyncio.sleep(0.05)
        assert closing > 10, "it does not say that it is leaving"
        async with asyncio.timeout(3):
            rest = [line async for line in lines]
        assert "event: resync" in rest, "the browser is told to look at the whole map again"
        # Put back by uvicorn after it has finished, for whoever sent it.
        assert await stopped == -signal.SIGTERM
    assert time.monotonic() - told_at < LEAVING_S + 3
    assert '"message":"stopped"' in running.log("api").replace(" ", "")
