"""Wires the parts together. Everything is built on first use, so the command line can create an
organiser without a payment provider's keys."""

from collections.abc import Callable
from datetime import UTC, datetime
from functools import cached_property

import httpx
from redis.asyncio import Redis

from ticketing import config
from ticketing.db.session import Database
from ticketing.store.client import open_redis
from ticketing.telemetry import Metrics, trace_queries


def utc_now() -> datetime:
    return datetime.now(tz=UTC)


class Container:
    def __init__(
        self,
        settings: config.Settings,
        *,
        clock: Callable[[], datetime] = utc_now,
        metrics: Metrics | None = None,
        transport: httpx.AsyncBaseTransport | None = None,
        traced: bool = False,
    ) -> None:
        """`transport` carries requests to providers somewhere else than the network."""
        self.settings = settings
        self.clock = clock
        self.metrics = metrics or Metrics()
        self._transport = transport
        self.traced = traced

    async def wait_for_database(self) -> None:
        """Every process that stays begins with this. A database that is being restarted or
        replaced is back within seconds, and whoever gives up at once looks broken to Compose."""
        await self.database.refuse_exempt_role(patience_s=45)

    async def close(self) -> None:
        """Close what was opened, and only that."""
        opened = vars(self)
        if "redis" in opened:
            await self.redis.aclose()
        if "database" in opened:
            await self.database.close()

    @cached_property
    def database(self) -> Database:
        database = Database(str(self.settings.database_url), pool_size=self.settings.pool_size)
        if self.traced:
            trace_queries(database.engine.sync_engine)
        return database

    @cached_property
    def redis(self) -> Redis:
        return open_redis(str(self.settings.redis_url))
