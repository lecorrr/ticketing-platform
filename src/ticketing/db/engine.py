from typing import Any

from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine


def open_engine(url: str, *, longest_s: float | None = 30, **options: Any) -> AsyncEngine:
    """An engine for a postgresql:// address, straight to the server or through PgBouncer.

    PgBouncer in transaction mode hands every transaction whichever server connection is free.
    Prepared statements survive that because PgBouncer (1.21 and newer, max_prepared_statements
    above 0) prepares them again where they are missing. What does not survive is anything set on
    the session, so nothing in this program sets any.

    A statement that takes longer than `longest_s` seconds is cancelled.
    """
    address = make_url(url).set(drivername="postgresql+asyncpg")
    # 40P01, a deadlock, and 40001 reach the caller as errors: no silent retry here.
    return create_async_engine(
        address,
        connect_args={"timeout": 5, "command_timeout": longest_s},
        # Errors end up in the log, and parameters are names and addresses of buyers.
        hide_parameters=True,
        **options,
    )
