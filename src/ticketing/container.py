"""Wires the parts together. Everything is built on first use, so the command line can create an
organiser without a payment provider's keys."""

import time
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from functools import cached_property

import httpx
from redis.asyncio import Redis

from ticketing import config
from ticketing.db.session import Database
from ticketing.security.keys import KeyRing
from ticketing.security.passwords import Passwords
from ticketing.security.seal import SecretBox
from ticketing.security.tokens import AccessTokens, InvitationTokens, ObjectTokens, Passes
from ticketing.services.accounts import AccountService
from ticketing.services.catalogue import Catalogue
from ticketing.services.events import EventService
from ticketing.services.orders import OrderService
from ticketing.services.owners import Owners
from ticketing.services.sessions import SessionService
from ticketing.services.waiting import WaitingService
from ticketing.store.client import open_redis
from ticketing.store.limits import Limiter
from ticketing.store.live import LiveMap
from ticketing.store.waiting_room import WaitingRoom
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

    @cached_property
    def limiter(self) -> Limiter:
        return Limiter(self.redis)

    @cached_property
    def _keys(self) -> KeyRing:
        return KeyRing(self.settings.secret_key.get_secret_value())

    @cached_property
    def passwords(self) -> Passwords:
        return Passwords()

    @cached_property
    def access_tokens(self) -> AccessTokens:
        return AccessTokens(self._keys)

    @cached_property
    def order_tokens(self) -> ObjectTokens:
        return ObjectTokens(self._keys, "order")

    @cached_property
    def invitations(self) -> InvitationTokens:
        return InvitationTokens(self._keys)

    @cached_property
    def passes(self) -> Passes:
        return Passes(self._keys)

    @cached_property
    def sessions(self) -> SessionService:
        return SessionService(
            database=self.database,
            passwords=self.passwords,
            access=self.access_tokens,
            box=SecretBox(self._keys.key("staff-second-factor")),
            clock=self.clock,
        )

    @cached_property
    def accounts(self) -> AccountService:
        return AccountService(
            database=self.database,
            passwords=self.passwords,
            invitations=self.invitations,
            clock=self.clock,
        )

    @cached_property
    def live(self) -> LiveMap:
        return LiveMap(self.redis, self.metrics)

    @cached_property
    def owners(self) -> Owners:
        return Owners(self.database)

    @cached_property
    def catalogue(self) -> Catalogue:
        return Catalogue(database=self.database, owners=self.owners, monotonic=time.monotonic)

    @cached_property
    def events(self) -> EventService:
        return EventService(database=self.database, live=self.live, clock=self.clock)

    @cached_property
    def waiting(self) -> WaitingService:
        return WaitingService(
            catalogue=self.catalogue,
            room=WaitingRoom(self.redis),
            passes=self.passes,
            metrics=self.metrics,
            clock=self.clock,
        )

    @cached_property
    def orders(self) -> OrderService:
        return OrderService(
            database=self.database,
            owners=self.owners,
            waiting=self.waiting,
            live=self.live,
            metrics=self.metrics,
            clock=self.clock,
            hold=timedelta(minutes=self.settings.hold_minutes),
        )
