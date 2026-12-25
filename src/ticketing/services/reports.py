"""What an organiser wants to know about an event, and what must be true of all of them."""

import logging
from dataclasses import dataclass
from uuid import UUID

from ticketing.db import people, reports
from ticketing.db.session import Database
from ticketing.telemetry import Metrics

log = logging.getLogger(__name__)

_EXAMPLES = 5


@dataclass(frozen=True, slots=True)
class Broken:
    organiser_id: UUID
    rule: str
    examples: list[str]


class ReportService:
    def __init__(self, *, database: Database, metrics: Metrics) -> None:
        self._database = database
        self._metrics = metrics

    async def verify(self) -> tuple[int, list[Broken]]:
        """Check the rules that hold everything together against every row of every organiser.
        Returns how many organisers were looked at, and what is broken."""
        async with self._database.as_nobody() as session:
            organisers = await people.all_organisers(session)
        found = []
        for organiser_id in organisers:
            async with self._database.as_organiser(organiser_id) as session:
                for rule, query in reports.BROKEN.items():
                    if examples := await reports.broken(session, query, how_many=_EXAMPLES):
                        found.append(Broken(organiser_id, rule, examples))
                        log.error(
                            "a rule is broken",
                            extra={
                                "rule": rule,
                                "organiser_id": organiser_id,
                                "examples": examples,
                            },
                        )
        self._metrics.broken_rules.set(len(found))
        return len(organisers), found
