"""Housekeeping, and a look at whether anything is being left undone."""

import logging
from collections.abc import Callable
from datetime import datetime

from ticketing.db import upkeep
from ticketing.db.session import Database

log = logging.getLogger(__name__)

OUTBOX_DAYS_AHEAD, OUTBOX_DAYS_KEPT = 14, 7
AUDIT_MONTHS_AHEAD, AUDIT_MONTHS_KEPT = 2, 24


class Upkeep:
    def __init__(
        self,
        *,
        database: Database,
        clock: Callable[[], datetime],
    ) -> None:
        self._database = database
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
