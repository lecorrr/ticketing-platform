"""Hands messages from the outbox to RabbitMQ.

A message is written in the transaction it belongs to, so it exists if and only if the change
does. It is marked as handed over after RabbitMQ has confirmed it. If this process dies in
between, the message goes out a second time.
"""

import asyncio
import logging
from collections.abc import Callable, Coroutine
from datetime import datetime
from typing import Any

from kombu.exceptions import OperationalError

from ticketing.core.errors import UnavailableError
from ticketing.db import outbox, upkeep
from ticketing.db.outbox import Message
from ticketing.db.session import Database
from ticketing.telemetry import Metrics, continuing

log = logging.getLogger(__name__)

_BATCH = 200
_LEASE_S = 30
_IDLE_S = 0.2
_AFTER_TROUBLE_S = 2.0
_LOOK_EVERY_S = 5.0


class Relay:
    def __init__(
        self,
        *,
        database: Database,
        publish: Callable[[Message], None],
        metrics: Metrics,
        clock: Callable[[], datetime],
    ) -> None:
        self._database = database
        self._publish = publish
        self._metrics = metrics
        self._clock = clock

    async def run(self) -> None:
        """Until it is cancelled. Several of these can run side by side."""
        async with asyncio.TaskGroup() as group:
            group.create_task(self._keep_handing_over())
            group.create_task(self._keep_looking())

    async def _keep_handing_over(self) -> None:
        while True:
            try:
                handed_over = await self.hand_over()
            except (UnavailableError, OperationalError, OSError) as error:
                # Nothing is lost: messages wait in the database until this works again.
                log.warning("the relay has to wait", extra={"problem": str(error)})
                await asyncio.sleep(_AFTER_TROUBLE_S)
                continue
            if handed_over < _BATCH:
                await asyncio.sleep(_IDLE_S)

    async def hand_over(self) -> int:
        async with self._database.as_nobody() as session:
            messages = await outbox.claim(session, how_many=_BATCH, lease_s=_LEASE_S)
        if not messages:
            return 0
        sent = 0
        try:
            for message in messages:
                with continuing(message.trace_parent):
                    await asyncio.to_thread(self._publish, message)
                sent += 1
        finally:
            # Also when RabbitMQ went away half-way: the first half has arrived.
            await _to_the_end(self._write_down(messages[:sent], messages[sent:]))
        return sent

    async def _write_down(self, sent: list[Message], left: list[Message]) -> None:
        async with self._database.as_nobody() as session:
            await outbox.mark_published(session, sent)
            if left:
                await outbox.release(session, left)

    async def _keep_looking(self) -> None:
        while True:
            try:
                await self.look()
            except UnavailableError as error:
                log.warning("the outbox cannot be looked at", extra={"problem": str(error)})
            await asyncio.sleep(_LOOK_EVERY_S)

    async def look(self) -> None:
        """Measure how much waits. This process and not a worker does it, because it is about
        whether anything gets to the workers at all."""
        async with self._database.as_nobody() as session:
            waiting, oldest_s = await outbox.backlog(session)
            days_left = await upkeep.partition_days_left(session, self._clock().date())
            log_archive_fails = await upkeep.log_archive_fails(session)
            backup_age_s = await upkeep.backup_age_s(session)
            offsite_age_s = await upkeep.offsite_age_s(session)
        self._metrics.outbox_waiting.set(waiting)
        self._metrics.outbox_oldest_seconds.set(oldest_s)
        for parent, days in days_left.items():
            self._metrics.partition_days_left.labels(parent).set(days)
        self._metrics.log_archive_fails.set(log_archive_fails)
        self._metrics.backup_age_seconds.set(backup_age_s)
        self._metrics.offsite_age_seconds.set(offsite_age_s)


async def _to_the_end(work: Coroutine[Any, Any, None]) -> None:
    """Whoever is told to stop meanwhile stops when this is done."""
    task = asyncio.create_task(work)
    try:
        await asyncio.shield(task)
    except asyncio.CancelledError:
        await task
        raise
