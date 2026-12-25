import asyncio

from alembic import context
from sqlalchemy import Connection, text
from sqlalchemy.pool import NullPool

from ticketing.db.engine import open_engine
from ticketing.db.migrations import LOCK_TIMEOUT
from ticketing.db.models import Base


def _migrate(connection: Connection) -> None:
    connection.execute(text(f"SET lock_timeout = '{LOCK_TIMEOUT}'"))  # a constant of ours
    connection.commit()
    context.configure(
        connection=connection,
        target_metadata=Base.metadata,
        # An index built CONCURRENTLY cannot be in a transaction with anything else.
        transaction_per_migration=True,
    )
    with context.begin_transaction():
        context.run_migrations()


async def _run() -> None:
    # However long it takes: an index of a large table takes minutes.
    engine = open_engine(context.config.attributes["owner_url"], longest_s=None, poolclass=NullPool)
    try:
        async with engine.connect() as connection:
            await connection.run_sync(_migrate)
            await connection.commit()
    finally:
        await engine.dispose()


asyncio.run(_run())
