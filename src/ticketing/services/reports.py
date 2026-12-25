"""What an organiser wants to know about an event, and what must be true of all of them."""

import logging
from dataclasses import dataclass
from uuid import UUID

from ticketing.core.access import Principal
from ticketing.core.errors import NotFoundError
from ticketing.core.ledger import Account, Booking
from ticketing.db import events, people, reports, tickets
from ticketing.db.reports import DaySales, ZoneSales
from ticketing.db.session import Database
from ticketing.telemetry import Metrics

log = logging.getLogger(__name__)

_EXAMPLES = 5


@dataclass(frozen=True, slots=True)
class Settlement:
    """From the ledger. Amounts are what they are called: nobody has to know about signs."""

    sold_kop: int
    refunded_kop: int
    owed_to_organiser_kop: int
    fees_kop: int
    # Money that belongs to buyers and is on its way back to them.
    owed_to_buyers_kop: int


@dataclass(frozen=True, slots=True)
class EventReport:
    zones: list[ZoneSales]
    days: list[DaySales]
    admitted: int
    tickets: int
    settlement: Settlement


@dataclass(frozen=True, slots=True)
class Broken:
    organiser_id: UUID
    rule: str
    examples: list[str]


class ReportService:
    def __init__(self, *, database: Database, metrics: Metrics) -> None:
        self._database = database
        self._metrics = metrics

    async def of_event(self, principal: Principal, event_id: UUID) -> EventReport:
        async with self._database.as_organiser(principal.organiser_id) as session:
            if await events.event_with_hall(session, event_id) is None:
                raise NotFoundError("no such event")
            admitted, sold = await tickets.admitted(session, event_id)
            return EventReport(
                zones=await reports.by_zone(session, event_id),
                days=await reports.by_day(session, event_id),
                admitted=admitted,
                tickets=sold,
                settlement=_settlement(await reports.by_account(session, event_id)),
            )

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


def _settlement(booked: dict[tuple[str, str], int]) -> Settlement:
    def total(account: Account, *kinds: Booking) -> int:
        return sum(
            amount
            for (kind, name), amount in booked.items()
            if name == account and (not kinds or kind in kinds)
        )

    return Settlement(
        sold_kop=-total(Account.ORGANISER, Booking.SALE),
        refunded_kop=total(Account.ORGANISER, Booking.REFUND),
        owed_to_organiser_kop=-total(Account.ORGANISER),
        fees_kop=-total(Account.FEES),
        owed_to_buyers_kop=-total(Account.BUYERS),
    )
