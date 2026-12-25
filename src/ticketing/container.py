"""Wires the parts together. Everything is built on first use, so the command line can create an
organiser without a payment provider's keys."""

import time
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from functools import cached_property

import httpx
from redis.asyncio import Redis

from ticketing import __version__, config
from ticketing.core.errors import ConfigError
from ticketing.core.payments import Provider
from ticketing.db.session import Database
from ticketing.providers.checkbox import Checkbox
from ticketing.providers.contract import PaymentProvider
from ticketing.providers.http import Pace, ProviderHttp
from ticketing.providers.liqpay import LiqPay
from ticketing.providers.mail import Mailer
from ticketing.providers.monobank import Monobank
from ticketing.providers.site import certificate_ends
from ticketing.security.keys import KeyRing
from ticketing.security.passwords import Passwords
from ticketing.security.seal import SecretBox
from ticketing.security.tickets import TicketSigner
from ticketing.security.tokens import AccessTokens, InvitationTokens, ObjectTokens, Passes
from ticketing.services.accounts import AccountService
from ticketing.services.catalogue import Catalogue
from ticketing.services.door import DoorService
from ticketing.services.events import EventService
from ticketing.services.fiscal import FiscalService
from ticketing.services.letters import LetterService
from ticketing.services.links import Links
from ticketing.services.orders import OrderService
from ticketing.services.owners import Owners
from ticketing.services.papers import Papers
from ticketing.services.payments import PaymentService
from ticketing.services.reconcile import Reconciliation
from ticketing.services.refunds import RefundService
from ticketing.services.reports import ReportService
from ticketing.services.sessions import SessionService
from ticketing.services.settlement import Settlement
from ticketing.services.upkeep import Upkeep
from ticketing.services.waiting import WaitingService
from ticketing.store.client import open_redis
from ticketing.store.limits import Limiter
from ticketing.store.live import LiveMap
from ticketing.store.waiting_room import WaitingRoom
from ticketing.telemetry import Metrics, trace_queries, trace_requests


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
        if "http" in opened:
            await self.http.aclose()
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
    def http(self) -> httpx.AsyncClient:
        """Redirects are not followed: a provider that sends us elsewhere is not our provider."""
        client = httpx.AsyncClient(
            transport=self._transport,
            limits=httpx.Limits(max_connections=50, max_keepalive_connections=10),
            headers={"user-agent": f"ticketing-platform/{__version__}"},
        )
        if self.traced:
            trace_requests(client)
        return client

    @cached_property
    def providers(self) -> dict[Provider, PaymentProvider]:
        if not self.settings.payment_providers:
            raise ConfigError("TICKETING_PAYMENT_PROVIDERS names no provider")
        return {name: self._provider(name) for name in self.settings.payment_providers}

    def _provider(self, name: Provider) -> PaymentProvider:
        http = ProviderHttp(name, self.http, self.metrics)
        if name is Provider.LIQPAY:
            liqpay = config.load(config.LiqPaySettings)
            production = self.settings.environment == "production"
            if production and liqpay.public_key.startswith("sandbox_"):
                raise ConfigError(
                    "LIQPAY_PUBLIC_KEY is a test key; anybody could buy tickets for nothing"
                )
            return LiqPay(
                http,
                public_key=liqpay.public_key,
                private_key=liqpay.private_key.get_secret_value(),
                base_url=liqpay.base_url,
                page_url=liqpay.page_url,
            )
        monobank = config.load(config.MonobankSettings)
        return Monobank(http, token=monobank.token.get_secret_value(), base_url=monobank.base_url)

    @cached_property
    def registrar(self) -> Checkbox:
        checkbox = config.load(config.CheckboxSettings)
        # Half a second to spare: a request that was slow on its way counts later over there.
        pace = Pace(checkbox.requests_in_10_s, 10.5)
        return Checkbox(
            ProviderHttp("checkbox", self.http, self.metrics, pace=pace),
            license_key=checkbox.license_key.get_secret_value(),
            pin_code=checkbox.pin_code.get_secret_value(),
            base_url=checkbox.base_url,
            version=__version__,
            clock=self.clock,
        )

    @cached_property
    def mailer(self) -> Mailer:
        return Mailer(self.settings.smtp_url.get_secret_value(), self.settings.mail_from)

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
    def signer(self) -> TicketSigner:
        return TicketSigner(self.settings.ticket_key.get_secret_value())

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

    @cached_property
    def links(self) -> Links:
        return Links(self.settings.public_url, self.order_tokens)

    @cached_property
    def settlement(self) -> Settlement:
        return Settlement(
            database=self.database, live=self.live, metrics=self.metrics, clock=self.clock
        )

    @cached_property
    def payments(self) -> PaymentService:
        return PaymentService(
            database=self.database,
            providers=self.providers,
            settlement=self.settlement,
            links=self.links,
            metrics=self.metrics,
            clock=self.clock,
            callback_url=self.settings.callback_url or self.settings.public_url,
            time_to_pay=timedelta(minutes=self.settings.payment_minutes),
        )

    @cached_property
    def refunds(self) -> RefundService:
        return RefundService(
            database=self.database,
            providers=self.providers,
            live=self.live,
            metrics=self.metrics,
            clock=self.clock,
        )

    @cached_property
    def fiscal(self) -> FiscalService:
        return FiscalService(database=self.database, registrar=self.registrar, clock=self.clock)

    @cached_property
    def reconciliation(self) -> Reconciliation:
        return Reconciliation(
            database=self.database,
            providers=self.providers,
            settlement=self.settlement,
            metrics=self.metrics,
            clock=self.clock,
        )

    @cached_property
    def papers(self) -> Papers:
        return Papers(database=self.database, signer=self.signer, clock=self.clock)

    @cached_property
    def letters(self) -> LetterService:
        return LetterService(
            database=self.database,
            mailer=self.mailer,
            papers=self.papers,
            links=self.links,
            invitations=self.invitations,
            metrics=self.metrics,
            clock=self.clock,
        )

    @cached_property
    def door(self) -> DoorService:
        return DoorService(database=self.database, signer=self.signer, clock=self.clock)

    @cached_property
    def reports(self) -> ReportService:
        return ReportService(database=self.database, metrics=self.metrics)

    @cached_property
    def upkeep(self) -> Upkeep:
        return Upkeep(
            database=self.database,
            metrics=self.metrics,
            clock=self.clock,
            site=self.settings.public_url,
            certificate_ends=certificate_ends,
        )
