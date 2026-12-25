"""What each command does. cli.py reads the arguments and calls these.

Imports are inside the functions: the worker has to set up its shared metrics before anything
counts, and `ticketing health` runs every few seconds and should not load all of the program.
"""

import asyncio
import json
import logging
import resource
import signal
import socket
import sys
import tempfile
import urllib.request
from collections.abc import Awaitable, Callable, Sequence
from datetime import datetime, timedelta
from functools import partial
from os import environ
from typing import TYPE_CHECKING
from uuid import UUID, uuid4

from ticketing import __version__
from ticketing.core.errors import ConfigError, ProviderBusyError

if TYPE_CHECKING:
    from ticketing.container import Container

log = logging.getLogger("ticketing")

# A web process that is told to stop goes on answering for so long and closes each connection with
# its answer. Caddy closes the ones it has not used for two seconds (deploy/caddy/Caddyfile). So
# none is left on which a request could still be coming when the process ends.
LEAVING_S = 4

# Three times as many as may follow seat maps (store/live.py), for the requests beside them.
_OPEN_FILES = 10_000


def _start(service: str, *, tracing: bool = True) -> "Container":
    """Logs, traces and settings, the same way in every process that stays."""
    from ticketing import config
    from ticketing.telemetry import start_logging

    settings = config.load(config.Settings)
    start_logging(service, __version__, settings.log_level, sys.stdout)
    log.info("starting", extra={"environment": settings.environment})
    return _build(service, tracing=tracing)


def _build(service: str, *, tracing: bool = True) -> "Container":
    from ticketing import config
    from ticketing.container import Container
    from ticketing.telemetry import start_tracing

    settings = config.load(config.Settings)
    if tracing and settings.otlp_url is not None:
        start_tracing(
            settings.otlp_url,
            service=service,
            version=__version__,
            environment=settings.environment,
            ratio=settings.trace_ratio,
        )
    return Container(settings, traced=tracing and settings.otlp_url is not None)


def _serve_metrics(container: "Container") -> None:
    """For the processes that count alone. A worker's do it together: jobs/worker.py."""
    from prometheus_client import ProcessCollector, start_http_server

    ProcessCollector(registry=container.metrics.registry)
    start_http_server(container.settings.metrics_port, registry=container.metrics.registry)


def _open_more_files() -> None:
    """Every page that follows a seat map takes one, and Docker gives a container 1,024 unless the
    program asks for more."""
    now, most = resource.getrlimit(resource.RLIMIT_NOFILE)
    if now < _OPEN_FILES:
        resource.setrlimit(resource.RLIMIT_NOFILE, (min(_OPEN_FILES, most), most))


def serve(*, host: str, port: int) -> None:
    import uvicorn

    from ticketing.api.app import create_app

    container = _start("api")
    _open_more_files()
    _serve_metrics(container)
    proxies = [str(network) for network in container.settings.trusted_proxies]

    class Server(uvicorn.Server):
        async def shutdown(self, sockets: list[socket.socket] | None = None) -> None:
            # Seat map streams never end by themselves, and the server would wait for them.
            asyncio.get_running_loop().call_later(LEAVING_S, container.live.end)
            await super().shutdown(sockets)

    server = Server(
        uvicorn.Config(
            create_app(lambda: container),
            host=host,
            port=port,
            log_config=None,
            access_log=False,
            server_header=False,
            # Puts the address from X-Forwarded-For where the program looks for the client's.
            proxy_headers=bool(proxies),
            forwarded_allow_ips=proxies,
            timeout_lame_duck=LEAVING_S,
            timeout_graceful_shutdown=8,
        )
    )
    server.run()
    if not server.started:
        sys.exit("the web server did not start")


def work(*, queues: Sequence[str], concurrency: int) -> None:
    """Without `queues`, all of them."""
    # The worker's processes add up what they count in files. The metrics library looks for the
    # directory when it is first imported, so this comes before the imports.
    with tempfile.TemporaryDirectory(prefix="ticketing-metrics-") as shared:
        environ["PROMETHEUS_MULTIPROC_DIR"] = shared
        try:
            _work(queues, concurrency)
        finally:
            del environ["PROMETHEUS_MULTIPROC_DIR"]


def _work(queues: Sequence[str], concurrency: int) -> None:
    from ticketing.jobs.tasks import Queue
    from ticketing.jobs.worker import create_worker, run_worker, serve_metrics

    if unknown := set(queues) - set(Queue):
        raise ConfigError(
            f"no such queue: {', '.join(sorted(unknown))}; there are {', '.join(Queue)}"
        )
    wanted = [Queue(name) for name in queues] or list(Queue)
    container = _start("worker", tracing=False)
    asyncio.run(_check_before_work(container, needs_registrar=Queue.FISCAL in wanted))
    app = create_worker(_broker(container), lambda: _build("worker"))
    serve_metrics(container.settings.metrics_port)
    run_worker(app, wanted, concurrency=concurrency)


async def _check_before_work(container: "Container", *, needs_registrar: bool) -> None:
    """What would make every task fail stops the worker here, before it takes any."""
    log.info("payment providers", extra={"providers": container.payments.available})
    if needs_registrar:
        log.info("fiscal receipts", extra={"registrar": type(container.registrar).__name__})
    await container.wait_for_database()
    await container.close()


def schedule(*, state: str) -> None:
    from ticketing.jobs.app import create_celery, declare_queues

    container = _start("scheduler")
    app = create_celery(_broker(container))
    declare_queues(app)
    _serve_metrics(container)
    app.Beat(schedule=state, loglevel="INFO", quiet=True).run()


def relay() -> None:
    from ticketing.jobs.app import create_celery, declare_queues, send
    from ticketing.jobs.relay import Relay

    container = _start("relay")
    app = create_celery(_broker(container))
    declare_queues(app)
    _serve_metrics(container)

    async def run(container: "Container") -> None:
        await container.wait_for_database()
        await Relay(
            database=container.database,
            publish=partial(send, app),
            metrics=container.metrics,
            clock=container.clock,
        ).run()

    _run_until_told(container, run)


def _broker(container: "Container") -> str | None:
    url = container.settings.broker_url
    return url.get_secret_value() if url else None


def _run_until_told(container: "Container", work: Callable[["Container"], Awaitable[None]]) -> None:
    async def main() -> None:
        running = asyncio.ensure_future(work(container))
        for told in (signal.SIGTERM, signal.SIGINT):
            asyncio.get_running_loop().add_signal_handler(told, running.cancel)
        try:
            await running
        except asyncio.CancelledError:
            log.info("stopped")
        finally:
            await container.close()

    asyncio.run(main())


def _once[T](work: Callable[["Container"], Awaitable[T]]) -> T:
    """One piece of work from the command line, with a container of its own."""

    from ticketing.telemetry import start_logging

    # What it finds goes to stdout. Warnings go beside it, so the output can be piped on.
    start_logging("cli", __version__, "WARNING", sys.stderr)

    async def main() -> T:
        container = _build("cli", tracing=False)
        try:
            await container.database.refuse_exempt_role()
            return await work(container)
        finally:
            await container.close()

    return asyncio.run(main())


def migrate(*, revision: str) -> None:
    from ticketing import config
    from ticketing.db.migrations import upgrade

    owner = config.load(config.OwnerSettings)
    if newer := upgrade(str(owner.owner_url), revision):
        log.warning("the schema is newer than this version, and stays", extra={"schema": newer})


def health(*, url: str) -> bool:
    try:
        with urllib.request.urlopen(url, timeout=4) as answer:  # noqa: S310 - from our own config
            return bool(answer.status == 200)
    except OSError:
        return False


def create_organiser(*, name: str, fee_percent: float, email: str, owner: str) -> tuple[UUID, str]:
    """Returns the organiser's id and the link with which the owner chooses a password."""
    organiser_id = uuid4()

    async def work(container: "Container") -> str:
        token = await container.accounts.create_organiser(
            organiser_id=organiser_id,
            name=name,
            fee_bps=round(fee_percent * 100),
            email=email,
            owner=owner,
        )
        return container.links.invitation(token)

    return organiser_id, _once(work)


def reset_access(*, email: str) -> str:
    """For an owner who has lost both password and phone and has no other owner to ask."""

    async def work(container: "Container") -> str:
        return container.links.invitation(await container.accounts.reset_access(email))

    return _once(work)


def verify() -> tuple[int, list[str]]:
    """How many organisers were looked at, and a line for each rule that is broken."""

    async def work(container: "Container") -> tuple[int, list[str]]:
        looked_at, broken = await container.reports.verify()
        return looked_at, [
            f"{item.rule}: {', '.join(item.examples)} (organiser {item.organiser_id})"
            for item in broken
        ]

    return _once(work)


def reconcile(*, since: datetime, until: datetime) -> list[str]:
    async def work(container: "Container") -> list[str]:
        return [
            json.dumps(
                {
                    "kind": item.kind,
                    "provider": item.provider,
                    "provider_ref": item.provider_ref,
                    "payment_id": str(item.payment_id) if item.payment_id else None,
                    "ours_kop": item.ours_kop,
                    "theirs_kop": item.theirs_kop,
                }
            )
            for item in await container.reconciliation.compare(since, until)
        ]

    return _once(work)


def keep_partitions() -> list[tuple[str, str]]:
    return _once(lambda container: container.upkeep.keep_partitions())


def retry_receipts(*, organiser_id: UUID) -> int:
    return _once(lambda container: container.fiscal.retry_failed(organiser_id))


def dead_letters(*, drop: bool) -> list[str]:
    """The messages that killed every worker that took them."""
    from ticketing.jobs.app import create_celery, read_dead_letters

    app = create_celery(_broker(_build("cli", tracing=False)))
    return [
        json.dumps(
            {
                "task": letter.task,
                "ids": letter.ids,
                "queue": letter.queue,
                "put_aside_at": letter.put_aside_at.isoformat(),
            }
        )
        for letter in read_dead_letters(app, drop=drop)
    ]


def doctor() -> list[tuple[str, bool, str]]:
    """Each thing the program needs, whether it is there, and what was found."""
    from ticketing import config

    settings = config.load(config.Settings)

    async def look() -> list[tuple[str, bool, str]]:
        from ticketing.container import Container

        container = Container(settings)
        try:
            return [
                await _look(name, check, container)
                for name, check in {
                    "settings": _look_at_settings,
                    "PostgreSQL": _look_at_postgres,
                    "Redis": _look_at_redis,
                    "RabbitMQ": _look_at_rabbitmq,
                    "mail server": _look_at_mail_server,
                    "payment providers": _look_at_providers,
                    "fiscal receipts": _look_at_registrar,
                    "certificate": _look_at_certificate,
                }.items()
            ]
        finally:
            await container.close()

    return asyncio.run(look())


type Check = Callable[["Container"], Awaitable[str]]


async def _look(name: str, check: Check, container: "Container") -> tuple[str, bool, str]:
    try:
        async with asyncio.timeout(15):
            return name, True, await check(container)
    except Exception as error:  # noqa: BLE001 - whatever it is, it goes on the screen
        return name, False, str(error) or type(error).__name__


async def _look_at_settings(container: "Container") -> str:
    settings = container.settings
    return f"ticketing {__version__}, {settings.environment}, {settings.public_url}"


async def _look_at_postgres(container: "Container") -> str:
    from sqlalchemy import text

    await container.database.refuse_exempt_role()
    async with container.database.as_nobody() as session:
        row = (
            await session.execute(
                text("SELECT current_setting('server_version') AS version, current_user AS role")
            )
        ).one()
    return f"{row.version}, as {row.role}"


async def _look_at_redis(container: "Container") -> str:
    info = await container.redis.info("server")
    return str(info["redis_version"])


async def _look_at_rabbitmq(container: "Container") -> str:
    from ticketing.jobs.app import create_celery

    def connect() -> str:
        app = create_celery(_broker(container))
        with app.connection_for_write() as connection:
            connection.ensure_connection(max_retries=1, timeout=5)
            about = connection.connection.server_properties
            return str(about.get("version", "connected"))

    return await asyncio.to_thread(connect)


async def _look_at_mail_server(container: "Container") -> str:
    return await container.mailer.greet()


async def _look_at_providers(container: "Container") -> str:
    """Asks each for its list of the last hour's payments, which only our own keys open."""
    now = container.clock()
    for provider in container.providers.values():
        await provider.settled(now - timedelta(hours=1), now)
    return ", ".join(container.payments.available)


async def _look_at_registrar(container: "Container") -> str:
    """Signs in and asks about a receipt that does not exist."""
    name = type(container.registrar).__name__
    try:
        await container.registrar.report(uuid4())
    except ProviderBusyError:
        # After a rush `cashier` needs every request that the registrar allows.
        return f"{name}, busy with receipts"
    return name


async def _look_at_certificate(container: "Container") -> str:
    from ticketing.providers.site import certificate_ends

    site = container.settings.public_url
    if not site.startswith("https://"):
        return f"none, {site} is not encrypted"
    return f"{site}, good until {await certificate_ends(site):%Y-%m-%d}"
