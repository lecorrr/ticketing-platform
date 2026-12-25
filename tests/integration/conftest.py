"""The real program on real PostgreSQL, Redis and RabbitMQ. Without them these tests are skipped on
a laptop and fail in the pipeline, where they have to run."""

import os
import socket
from collections.abc import AsyncIterator, Awaitable, Callable, Iterator
from urllib.parse import urlsplit
from uuid import uuid4

import asyncpg
import httpx
import pytest

from tests.support.clock import Clock
from tests.support.people import Organiser, add_member
from tests.support.sales import Shop
from tests.support.settings import DATABASE, make_settings
from tests.support.simulators import Providers
from ticketing.api.app import create_app
from ticketing.container import Container
from ticketing.core.access import Role
from ticketing.db.migrations import upgrade

SERVICES = {
    "PostgreSQL": os.environ.get("TEST_POSTGRES", "127.0.0.1:55432"),
    "Redis": os.environ.get("TEST_REDIS", "127.0.0.1:55379"),
    "RabbitMQ": os.environ.get("TEST_RABBITMQ", "127.0.0.1:55672"),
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


@pytest.fixture(scope="session")
def clock() -> Clock:
    return Clock()


@pytest.fixture(autouse=True)
def _present(clock: Clock) -> Iterator[None]:
    clock.reset()
    yield
    # Again, because what the next module shares is made before its first test.
    clock.reset()


@pytest.fixture(scope="session")
def all_providers() -> Providers:
    return Providers()


@pytest.fixture
def providers(all_providers: Providers) -> Providers:
    """With nothing going wrong, until a test says what should."""
    from simulators.faults import Faults

    all_providers.simulators.trouble.faults = Faults()
    return all_providers


@pytest.fixture(scope="session")
async def worker(migrated: str, clock: Clock, all_providers: Providers) -> AsyncIterator[Container]:
    """The program as the jobs run it, with the worker's rights in the database."""
    container = Container(
        make_settings("ticketing_worker"), clock=clock, transport=all_providers.transport
    )
    await container.redis.flushdb()
    yield container
    await container.close()


@pytest.fixture(scope="session")
async def web(migrated: str, clock: Clock, all_providers: Providers) -> AsyncIterator[Container]:
    """The program as the web processes run it, with the API's rights in the database."""
    container = Container(
        make_settings("ticketing_api"), clock=clock, transport=all_providers.transport
    )
    yield container
    await container.close()


@pytest.fixture(scope="session")
async def api(
    web: Container, worker: Container, all_providers: Providers
) -> AsyncIterator[httpx.AsyncClient]:
    app = create_app(lambda: web)
    transport = httpx.ASGITransport(app=app, client=("203.0.113.7", 1234))
    all_providers.to_program.to = transport
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        yield client


NewOrganiser = Callable[[], Awaitable[Organiser]]


@pytest.fixture(scope="session")
def new_organiser(worker: Container, web: Container, api: httpx.AsyncClient) -> NewOrganiser:
    """Every test works with an organiser of its own, so tests do not see each other's data."""

    async def make() -> Organiser:
        from ticketing.db.models import Organiser as Row

        organiser_id = uuid4()
        async with worker.database.as_organiser(organiser_id) as session:
            session.add(Row(id=organiser_id, name="Test Concerts", fee_bps=500))
        owner = await add_member(web, api, organiser_id, Role.OWNER, fresh=True)
        return Organiser(organiser_id, web, api, owner)

    return make


@pytest.fixture
async def organiser(new_organiser: NewOrganiser) -> Organiser:
    return await new_organiser()


@pytest.fixture
def shop(api: httpx.AsyncClient, worker: Container, providers: Providers) -> Shop:
    return Shop(api, worker, providers)


@pytest.fixture(autouse=True)
async def _no_limits_from_before(worker: Container) -> None:
    keys = [key async for key in worker.redis.scan_iter("limit:*")]
    if keys:
        await worker.redis.delete(*keys)
