"""The program is started while its database is still being replaced."""

import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from tests.integration.conftest import SERVICES
from tests.support.processes import Processes, free_port
from tests.support.settings import DATABASE


@asynccontextmanager
async def passed_on(port: int, address: str) -> AsyncIterator[None]:
    """From now on somebody answers at this port."""

    async def copy(source: asyncio.StreamReader, target: asyncio.StreamWriter) -> None:
        while piece := await source.read(65536):
            target.write(piece)
            await target.drain()
        target.close()

    async def talk(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        host, _, number = address.partition(":")
        its_reader, its_writer = await asyncio.open_connection(host, int(number))
        async with asyncio.TaskGroup() as both:
            both.create_task(copy(reader, its_writer))
            both.create_task(copy(its_reader, writer))

    server = await asyncio.start_server(talk, "127.0.0.1", port)
    try:
        yield
    finally:
        server.close()
        server.close_clients()


async def says(processes: Processes, name: str, what: str) -> None:
    async with asyncio.timeout(20):
        while what not in processes.log(name):  # noqa: ASYNC110 - it is another process
            await asyncio.sleep(0.05)


async def test_a_web_process_waits_for_its_database(migrated: str) -> None:
    port = free_port()
    services = SERVICES | {"PostgreSQL": f"127.0.0.1:{port}"}
    with Processes(database=DATABASE, services=services) as processes:
        processes.start("api")
        await says(processes, "api", "waiting for the database")
        async with passed_on(port, SERVICES["PostgreSQL"]):
            await says(processes, "api", "Application startup complete")
