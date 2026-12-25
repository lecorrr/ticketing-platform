"""What each command does. cli.py reads the arguments and calls these.

Imports are inside the functions: the worker has to set up its shared metrics before anything
counts, and `ticketing health` runs every few seconds and should not load all of the program.
"""

import asyncio
import logging
import socket
import sys
import urllib.request
from typing import TYPE_CHECKING

from ticketing import __version__

if TYPE_CHECKING:
    from ticketing.container import Container

log = logging.getLogger("ticketing")

# A web process that is told to stop goes on answering for so long and closes each connection with
# its answer. Caddy closes the ones it has not used for two seconds (deploy/caddy/Caddyfile). So
# none is left on which a request could still be coming when the process ends.
LEAVING_S = 4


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


def serve(*, host: str, port: int) -> None:
    import uvicorn

    from ticketing.api.app import create_app

    container = _start("api")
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
