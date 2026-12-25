"""Housekeeping, and a look at whether anything is being left undone."""

import logging
from collections.abc import Callable
from datetime import datetime, timedelta

from ticketing.db import payments, people, upkeep
from ticketing.db.session import Database
from ticketing.telemetry import Metrics

log = logging.getLogger(__name__)

# Long enough to look into a complaint; callbacks hold a masked card number.
CALLBACKS_KEPT = timedelta(days=60)
SESSIONS_KEPT = timedelta(days=90)
OUTBOX_DAYS_AHEAD, OUTBOX_DAYS_KEPT = 14, 7
AUDIT_MONTHS_AHEAD, AUDIT_MONTHS_KEPT = 2, 24


class Upkeep:
    def __init__(
        self,
        *,
        database: Database,
        metrics: Metrics,
        clock: Callable[[], datetime],
    ) -> None:
        self._database = database
        self._metrics = metrics
        self._clock = clock

    async def keep_partitions(self) -> list[tuple[str, str]]:
        """Make room for the days to come and drop what is old enough."""
        async with self._database.as_nobody() as session:
            changes = await upkeep.keep_partitions(
                session,
                today=self._clock().date(),
                outbox_days_ahead=OUTBOX_DAYS_AHEAD,
                outbox_days_kept=OUTBOX_DAYS_KEPT,
                audit_months_ahead=AUDIT_MONTHS_AHEAD,
                audit_months_kept=AUDIT_MONTHS_KEPT,
            )
        for change, partition in changes:
            log.info("partition", extra={"change": change, "partition": partition})
        return changes

    async def forget(self) -> tuple[int, int]:
        """Delete what there is no reason to keep any more: old callbacks and old sessions."""
        now = self._clock()
        async with self._database.as_nobody() as session:
            callbacks = await payments.forget_old_callbacks(session, before=now - CALLBACKS_KEPT)
            organisers = await people.all_organisers(session)
        sessions = 0
        for organiser_id in organisers:
            async with self._database.as_organiser(organiser_id) as session:
                sessions += await people.forget_old_sessions(session, before=now - SESSIONS_KEPT)
        return callbacks, sessions

    async def look_for_overdue(self) -> dict[str, int]:
        """Work whose time came minutes ago. Something is down or stuck if there is any."""
        async with self._database.as_nobody() as session:
            counted = await upkeep.overdue(session)
        for kind, count in counted.items():
            self._metrics.overdue.labels(kind).set(count)
        return counted
