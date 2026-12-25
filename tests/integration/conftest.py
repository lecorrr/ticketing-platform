"""The real program on real PostgreSQL, Redis and RabbitMQ. Without them these tests are skipped on
a laptop and fail in the pipeline, where they have to run."""

import os
import socket
from collections.abc import AsyncIterator
from urllib.parse import urlsplit

import asyncpg
import pytest

from tests.support.settings import DATABASE
from ticketing.db.migrations import upgrade

SERVICES = {
    "PostgreSQL": os.environ.get("TEST_POSTGRES", "127.0.0.1:55432"),
}


@pytest.fixture(scope="session", autouse=True)
def services() -> None:
    for name, address in SERVICES.items():
        parts = urlsplit(f"//{address}")
        try:
            socket.create_connection((parts.hostname, parts.port), timeout=2).close()
        except OSError:
            problem = f"{name} does not answer at {address}; run 'make services' first"
            if os.environ.get("CI"):
                pytest.fail(problem)
            pytest.skip(problem)


@pytest.fixture(scope="session")
async def superuser(services: None) -> AsyncIterator[asyncpg.Connection]:
    """A new database for this run, and a connection that sees everything in it."""
    address = f"postgresql://postgres:test@{SERVICES['PostgreSQL']}"
    server = await asyncpg.connect(f"{address}/postgres")
    await server.execute(f"DROP DATABASE IF EXISTS {DATABASE} WITH (FORCE)")
    await server.execute(f"CREATE DATABASE {DATABASE} OWNER ticketing_owner")
    await server.close()
    connection = await asyncpg.connect(f"{address}/{DATABASE}")
    yield connection
    await connection.close()


@pytest.fixture(scope="session")
async def migrated(superuser: asyncpg.Connection) -> str:
    """The owner's address of a database with every migration applied."""
    import asyncio

    owner_url = f"postgresql://ticketing_owner:test@{SERVICES['PostgreSQL']}/{DATABASE}"
    # Alembic starts an event loop of its own.
    await asyncio.to_thread(upgrade, owner_url)
    return owner_url
