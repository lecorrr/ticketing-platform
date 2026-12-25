import asyncio
import logging
import time
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.exc import DBAPIError, InterfaceError, OperationalError
from sqlalchemy.exc import TimeoutError as PoolTimeoutError
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession

from ticketing.core.errors import BusyError, ConfigError, UnavailableError
from ticketing.db.engine import open_engine

log = logging.getLogger(__name__)

# https://www.postgresql.org/docs/18/errcodes-appendix.html
_SERVER_BUSY_OR_GONE = ("08", "53", "57P", "57014", "55P03")

_ROLE_CHECK = text("""
    SELECT r.rolsuper OR r.rolbypassrls OR EXISTS (
        SELECT FROM pg_class c
        WHERE c.relrowsecurity AND pg_has_role(c.relowner, 'USAGE')
    ) FROM pg_roles r WHERE r.rolname = current_user
""")


class Database:
    """Transactions, each bound to one organiser or to none.

    Row-level security shows a transaction only the rows of the organiser it is bound to. The
    binding is a setting local to the transaction, so nothing of it is left on the connection for
    whoever gets that connection from the pool next.
    """

    def __init__(self, url: str, *, pool_size: int, connection_wait_s: float = 5) -> None:
        self.engine: AsyncEngine = open_engine(
            url,
            pool_size=pool_size,
            max_overflow=0,
            pool_timeout=connection_wait_s,
            pool_pre_ping=False,
        )

    @asynccontextmanager
    async def as_organiser(self, organiser_id: UUID) -> AsyncIterator[AsyncSession]:
        async with self._transaction() as session:
            await session.execute(
                text("SELECT set_config('app.organiser', :organiser, true)"),
                {"organiser": str(organiser_id)},
            )
            yield session

    @asynccontextmanager
    async def as_nobody(self) -> AsyncIterator[AsyncSession]:
        """For the functions in "lookup" and for tables that belong to no organiser. A tenant's
        table looks empty from here."""
        async with self._transaction() as session:
            yield session

    @asynccontextmanager
    async def _transaction(self) -> AsyncIterator[AsyncSession]:
        try:
            async with (
                AsyncSession(self.engine, expire_on_commit=False, autoflush=False) as session,
                session.begin(),
            ):
                yield session
        except PoolTimeoutError as error:
            raise BusyError("every connection to the database is in use") from error
        except OSError as error:
            raise UnavailableError("the database does not answer") from error
        except DBAPIError as error:
            if is_outage(error):
                raise UnavailableError("the database does not answer") from error
            raise

    async def refuse_exempt_role(self, *, patience_s: float = 0) -> None:
        """Stop if this role would see every organiser's rows. That happens when somebody points
        the program at the owner's account, and nothing else would show it."""
        if await self._is_exempt(give_up_at=time.monotonic() + patience_s):
            raise ConfigError(
                "the database role is not subject to row-level security;"
                " use ticketing_api or ticketing_worker"
            )

    async def _is_exempt(self, *, give_up_at: float) -> bool:
        while True:
            try:
                async with self.as_nobody() as session:
                    return bool(await session.scalar(_ROLE_CHECK))
            except UnavailableError as error:
                if time.monotonic() >= give_up_at:
                    raise
                log.warning("waiting for the database", extra={"problem": str(error.__cause__)})
            await asyncio.sleep(1)

    async def close(self) -> None:
        await self.engine.dispose()


def is_outage(error: DBAPIError) -> bool:
    """Whether the server is down, restarting or too busy, as opposed to refusing the statement."""
    if error.connection_invalidated or isinstance(error, InterfaceError):
        return True
    state = getattr(error.orig, "sqlstate", None)
    if state is None:
        return isinstance(error, OperationalError)
    return str(state).startswith(_SERVER_BUSY_OR_GONE)


def violated(error: DBAPIError) -> str | None:
    """The name of the constraint that refused a row, or None if something else went wrong."""
    cause = error.orig.__cause__ if error.orig is not None else None
    name = getattr(cause, "constraint_name", None)
    return str(name) if name else None
