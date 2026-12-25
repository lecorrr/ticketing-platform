"""What a migration has to put up with on a system that is being used."""

import asyncio
import time
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

import asyncpg
import pytest

from tests.integration.conftest import SERVICES
from tests.support.settings import DATABASE
from ticketing.db.migrations import upgrade

SCRATCH = f"{DATABASE}_upgrade"
_ORGANISER = "10000000-0000-7000-8000-000000000001"
_ORDER = f"""
    INSERT INTO orders (organiser_id, event_id, number, email, buyer_name, language, tickets_kop,
                        fee_kop, hold_expires_at, idempotency_key, request_hash)
    SELECT '{_ORGANISER}', uuidv7(), $1 || '-' || upper(lpad(to_hex(n), 4, '0')),
           'buyer' || n || '@example.com', 'Buyer', 'uk', 100, 0, now(), uuidv7(), ''
    FROM generate_series(1, $2::int) n
"""  # noqa: S608 - a constant


@asynccontextmanager
async def _connected() -> AsyncIterator[asyncpg.Connection]:
    """As the superuser and without foreign keys, so that rows can stand for themselves."""
    connection = await asyncpg.connect(
        f"postgresql://postgres:test@{SERVICES['PostgreSQL']}/{SCRATCH}",
        server_settings={"session_replication_role": "replica"},
    )
    try:
        yield connection
    finally:
        await connection.close()


@pytest.fixture
async def owner(superuser: asyncpg.Connection) -> str:
    """The owner's address of a database with the schema of the version before."""
    await superuser.execute(f"DROP DATABASE IF EXISTS {SCRATCH} WITH (FORCE)")
    await superuser.execute(f"CREATE DATABASE {SCRATCH} OWNER ticketing_owner")
    address = f"postgresql://ticketing_owner:test@{SERVICES['PostgreSQL']}/{SCRATCH}"
    await asyncio.to_thread(upgrade, address, "0006")
    return address


async def test_indexes_are_built_while_people_go_on_buying(owner: str) -> None:
    """Somebody has ordered and not finished. An ordinary CREATE INDEX would wait for that, and
    everybody who orders after it would wait for the CREATE INDEX."""
    async with _connected() as slow, _connected() as buyer:
        unfinished = slow.transaction()
        await unfinished.start()
        await slow.execute(_ORDER, "0000", 1)
        building = asyncio.create_task(asyncio.to_thread(upgrade, owner))
        await buyer.execute("SET lock_timeout = '500ms'")
        batch, until = 0, time.monotonic() + 1
        while time.monotonic() < until:
            batch += 1
            await buyer.execute(_ORDER, f"{batch:04d}", 10)
        assert not building.done(), "there was nothing to wait for, so this has shown nothing"
        await unfinished.commit()
        await building
        assert await _all_indexes_work(buyer)
        plan = await buyer.fetch(
            "EXPLAIN SELECT id FROM orders WHERE organiser_id = $1 AND email = 'buyer7@example.com'"
            " ORDER BY id DESC LIMIT 50",
            _ORGANISER,
        )
        assert "orders_of_buyer_everywhere" in str(plan)


async def test_an_index_that_was_cut_off_is_built_again(owner: str) -> None:
    async with _connected() as slow, _connected() as impatient:
        unfinished = slow.transaction()
        await unfinished.start()
        await slow.execute(_ORDER, "0000", 1)
        await impatient.execute("SET lock_timeout = '50ms'")
        with pytest.raises(asyncpg.LockNotAvailableError):
            await impatient.execute(
                "CREATE INDEX CONCURRENTLY orders_of_buyer_everywhere ON orders (email)"
            )
        await unfinished.commit()
        assert not await _all_indexes_work(impatient)
        await asyncio.to_thread(upgrade, owner)
        assert await _all_indexes_work(impatient)


async def test_a_version_that_was_taken_back_starts_on_the_newer_schema(owner: str) -> None:
    async with _connected() as somebody:
        await somebody.execute("UPDATE alembic_version SET version_num = '9999'")
        assert await asyncio.to_thread(upgrade, owner) == "9999"
        assert await somebody.fetchval("SELECT version_num FROM alembic_version") == "9999"


async def _all_indexes_work(connection: asyncpg.Connection) -> bool:
    return bool(await connection.fetchval("SELECT bool_and(indisvalid) FROM pg_index"))
