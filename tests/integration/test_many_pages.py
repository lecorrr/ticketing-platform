"""More people look at seat maps than a web process gets open files for. Docker gives a container
1,024, and every page that follows a map takes one."""

import asyncio
import re
from collections.abc import AsyncIterator
from contextlib import AsyncExitStack

import httpx
import pytest

from tests.integration.conftest import SERVICES
from tests.support.people import Organiser
from tests.support.processes import Processes
from tests.support.settings import DATABASE
from tests.support.shows import put_on

FILES = 100


@pytest.fixture
async def running(migrated: str) -> AsyncIterator[Processes]:
    with Processes(database=DATABASE, services=SERVICES, open_files=FILES) as processes:
        processes.start("api")
        await processes.wait_for("api", "/health/ready")
        yield processes


async def test_everybody_can_follow_the_map_and_leave(
    running: Processes, organiser: Organiser
) -> None:
    event = (await put_on(organiser)).id
    async with (
        asyncio.timeout(20),
        httpx.AsyncClient(
            base_url=f"http://127.0.0.1:{running.ports['api']}",
            limits=httpx.Limits(max_connections=None),
        ) as browsers,
        AsyncExitStack() as pages,
    ):
        # Kept, because a stream that nobody reads any more is closed.
        streams = []
        for _ in range(2 * FILES):
            opened = browsers.stream("GET", f"/v1/events/{event}/live")
            streams.append((await pages.enter_async_context(opened)).aiter_lines())
            assert (await anext(streams[-1])).startswith("retry: ")
        assert await following(running) == 2 * FILES
    for _ in range(100):
        if not (left := await following(running)):
            break
        await asyncio.sleep(0.05)
    assert left == 0


async def following(running: Processes) -> float:
    async with httpx.AsyncClient() as prometheus:
        answer = await prometheus.get(f"http://127.0.0.1:{running.metrics['api']}/metrics")
    [line] = re.findall(r"^ticketing_live_clients (.+)$", answer.text, re.MULTILINE)
    return float(line)
