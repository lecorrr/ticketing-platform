"""A worker: a parent that talks to RabbitMQ and children that do the work.

The program's code is asynchronous and Celery's is not. Each child therefore keeps one event loop
and one container for its whole life and runs every task on them, so connections are reused from
task to task.
"""

import asyncio
import logging
import os
from collections.abc import Callable, Sequence
from contextvars import copy_context
from typing import Any
from uuid import UUID

from celery import Celery, signals
from celery.worker.consumer import Consumer
from prometheus_client import CollectorRegistry, start_http_server
from prometheus_client.multiprocess import MultiProcessCollector, mark_process_dead

from ticketing.container import Container
from ticketing.core.errors import UnavailableError
from ticketing.jobs.app import create_celery, declare_queues
from ticketing.jobs.tasks import ANNOUNCED, SWEEPS, Job, Queue, Sweep

log = logging.getLogger(__name__)


class PlainConsumer(Consumer):
    """Celery's own, without the 28 queues it makes on quorum brokers for tasks that are to run
    later. When something is due stands in the database here, so no task is ever sent that way."""

    class Blueprint(Consumer.Blueprint):
        default_steps = tuple(
            step for step in Consumer.Blueprint.default_steps if "DelayedDelivery" not in str(step)
        )


class Child:
    """What one worker process holds."""

    def __init__(self, build: Callable[[], Container]) -> None:
        self._build = build
        self._runner: asyncio.Runner | None = None
        self._container: Container | None = None

    def start(self, **_: Any) -> None:
        """Only after the fork: neither a loop nor a connection survives being copied."""
        self._runner = asyncio.Runner()
        self._container = self._build()
        self._container.metrics.start_at_zero(tasks=[*SWEEPS, *ANNOUNCED])

    def stop(self, **_: Any) -> None:
        if self._runner is not None and self._container is not None:
            self._runner.run(self._container.close())
            self._runner.close()
        mark_process_dead(os.getpid())

    def handle(self, name: str, job: Job | Sweep, ids: list[str]) -> None:
        if self._runner is None or self._container is None:
            raise RuntimeError("a task was started before its process was ready")
        metrics = self._container.metrics
        try:
            # In the context of this task, which carries its trace. The runner would use that of
            # the first task it ever ran.
            self._runner.run(_within_limit(self._container, job, ids), context=copy_context())
        except UnavailableError as error:
            # Something is down. The work stays due and is found again by the next sweep.
            metrics.tasks.labels(name, "unavailable").inc()
            log.warning("a task has to wait", extra={"task": name, "problem": str(error)})
        except Exception:
            # Caught here, at the edge of the process, because Celery would only log it.
            metrics.tasks.labels(name, "failed").inc()
            log.exception("a task failed", extra={"task": name, "ids": ids})
        else:
            metrics.tasks.labels(name, "done").inc()


async def _within_limit(container: Container, job: Job | Sweep, ids: list[str]) -> None:
    async with asyncio.timeout(job.limit_s):
        await job.run(container, *map(UUID, ids))


def create_worker(broker_url: str | None, build: Callable[[], Container]) -> Celery:
    child = Child(build)
    signals.worker_process_init.connect(child.start, weak=False)
    signals.worker_process_shutdown.connect(child.stop, weak=False)
    app = create_celery(broker_url, child.handle)
    app.conf.worker_consumer = f"{__name__}:{PlainConsumer.__name__}"
    return app


def serve_metrics(port: int) -> None:
    """What all children have counted together, from the files they share."""
    registry = CollectorRegistry()
    MultiProcessCollector(registry)
    start_http_server(port, registry=registry)


def run_worker(app: Celery, wanted: Sequence[Queue], *, concurrency: int) -> None:
    """Until it is told to stop. It then finishes what it is doing and takes nothing new."""
    declare_queues(app)
    app.worker_main(
        [
            "--quiet",
            "worker",
            f"--queues={','.join(wanted)}",
            f"--concurrency={concurrency}",
            "--loglevel=INFO",
            "--without-gossip",
            "--without-mingle",
            "--without-heartbeat",
        ]
    )
