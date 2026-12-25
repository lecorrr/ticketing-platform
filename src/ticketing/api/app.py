import asyncio
import contextlib
import logging
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager

from fastapi import FastAPI
from opentelemetry.instrumentation.fastapi import FastAPIInstrumentor

from ticketing import __version__
from ticketing.api import problems
from ticketing.api.gate import Gate
from ticketing.api.middleware import BodyLimit, RequestContext
from ticketing.api.routes import door, health, orders, organiser, payments, public, sales, staff
from ticketing.container import Container

log = logging.getLogger(__name__)

MAX_BODY_BYTES = 512 * 1024
ROUTERS = (
    health.router,
    public.router,
    orders.router,
    payments.router,
    payments.callbacks,
    staff.router,
    organiser.router,
    sales.router,
    door.router,
)


def create_app(build: Callable[[], Container]) -> FastAPI:
    """The program as a web application. `build` is called here once and nothing is opened before
    the server starts."""
    container = build()

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        await container.wait_for_database()
        # Read now, so that a missing key stops the start and not somebody's payment.
        log.info("payment providers", extra={"providers": container.payments.available})
        listening = asyncio.create_task(container.live.run(), name="live maps")
        listening.add_done_callback(_report_death)
        log.info("started", extra={"environment": container.settings.environment})
        yield
        listening.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await listening
        await container.close()
        log.info("stopped")

    app = FastAPI(
        title="Ticketing",
        version=__version__,
        lifespan=lifespan,
        # The interactive page needs scripts from elsewhere; the document itself is enough.
        docs_url=None,
        redoc_url=None,
        openapi_url="/v1/openapi.json",
    )
    app.state.container = container
    app.state.gate = Gate(container.settings.requests_at_once)
    problems.install(app)
    for router in ROUTERS:
        app.include_router(router)
    if container.traced:
        FastAPIInstrumentor.instrument_app(
            app, excluded_urls="/health/", exclude_spans=["receive", "send"]
        )
    app.add_middleware(BodyLimit, max_bytes=MAX_BODY_BYTES)
    app.add_middleware(RequestContext, metrics=container.metrics)
    return app


def _report_death(task: asyncio.Task[None]) -> None:
    """A background task that stops by itself says so; nobody waits for its result."""
    if not task.cancelled() and (error := task.exception()) is not None:
        log.critical("a background task died", extra={"task": task.get_name()}, exc_info=error)
