"""Letting people in.

A phone at the door checks a ticket's signature by itself. With a connection it also asks here,
and here the ticket is used up, under a lock: of two people with copies of one ticket the first
gets in. Without a connection the phone lets in whoever has a genuine code it has not seen, and
sends its scans later. Then a copy that got in through another door shows up as a second
admission, which is the most that can be had without a network.
"""

import base64
import logging
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from ticketing.core.access import Principal
from ticketing.core.errors import NotFoundError
from ticketing.core.tickets import ScanOutcome, TicketStatus
from ticketing.db import tickets
from ticketing.db.models import Event
from ticketing.db.session import Database
from ticketing.security.tickets import TicketSigner

log = logging.getLogger(__name__)

# Doors open before the event and stay open into the night.
_AHEAD = timedelta(hours=24)
_BACK = timedelta(hours=18)


@dataclass(frozen=True, slots=True)
class NewScan:
    id: UUID
    code: str
    scanned_at: datetime
    offline: bool


@dataclass(frozen=True, slots=True)
class Scanned:
    id: UUID
    outcome: ScanOutcome
    # Where to go, for somebody who may come in.
    section: str | None = None
    row: str | None = None
    seat: str | None = None
    # When the ticket was used, for somebody who may not.
    used_at: datetime | None = None


@dataclass(frozen=True, slots=True)
class DoorList:
    """All a phone needs to work without a connection."""

    event: Event
    public_key: str
    not_welcome: list[tuple[UUID, str]]
    admitted: int
    tickets: int


class DoorService:
    def __init__(
        self, *, database: Database, signer: TicketSigner, clock: Callable[[], datetime]
    ) -> None:
        self._database = database
        self._signer = signer
        self._clock = clock

    async def events(self, principal: Principal) -> list[tuple[Event, str]]:
        now = self._clock()
        async with self._database.as_organiser(principal.organiser_id) as session:
            return await tickets.events_between(session, now - _BACK, now + _AHEAD)

    async def door_list(self, principal: Principal, event_id: UUID) -> DoorList:
        key = base64.urlsafe_b64encode(self._signer.public_key).decode().rstrip("=")
        async with self._database.as_organiser(principal.organiser_id) as session:
            event = await _event(session, event_id)
            return DoorList(
                event,
                key,
                await tickets.not_welcome(session, event_id),
                *await tickets.admitted(session, event_id),
            )

    async def scan(
        self, principal: Principal, event_id: UUID, scans: Sequence[NewScan]
    ) -> list[Scanned]:
        """One scan as it happens, or everything a phone has collected while it was offline. Each
        is a transaction of its own, so half a batch that got through stays through."""
        async with self._database.as_organiser(principal.organiser_id) as session:
            await _event(session, event_id)
        return [await self._scan(principal, event_id, scan) for scan in scans]

    async def _scan(self, principal: Principal, event_id: UUID, scan: NewScan) -> Scanned:
        now = self._clock()
        claim = self._signer.check(scan.code)
        async with self._database.as_organiser(principal.organiser_id) as session:
            ticket = await tickets.lock(session, claim.ticket_id) if claim else None
            before = await tickets.earlier_scan(session, scan.id)
            if before is not None:
                return Scanned(scan.id, ScanOutcome(before.outcome))
            if claim is None:
                outcome = ScanOutcome.FORGED
            elif claim.event_id != event_id or ticket is None:
                # Genuine and for another event, perhaps one of another organiser.
                outcome = ScanOutcome.WRONG_EVENT
            else:
                outcome = {
                    TicketStatus.VALID: ScanOutcome.ADMITTED,
                    TicketStatus.USED: ScanOutcome.ALREADY_USED,
                    TicketStatus.VOID: ScanOutcome.VOID,
                }[TicketStatus(ticket.status)]
            # A phone's clock can be wrong; what has not happened yet did not happen.
            at = min(scan.scanned_at, now) if scan.offline else now
            result = Scanned(scan.id, outcome)
            if ticket is not None and outcome is ScanOutcome.ALREADY_USED:
                result = Scanned(scan.id, outcome, used_at=ticket.used_at)
                if scan.offline:
                    log.warning("a ticket was used twice", extra={"ticket_id": ticket.id})
            if ticket is not None and outcome is ScanOutcome.ADMITTED:
                ticket.status = TicketStatus.USED
                ticket.used_at = at
                place = await tickets.place(session, event_id, ticket.place)
                if place is not None:
                    result = Scanned(
                        scan.id, outcome, place.section, place.row_label, place.seat_label
                    )
            known = ticket is not None and outcome is not ScanOutcome.WRONG_EVENT
            await tickets.write_scan(
                session,
                {
                    "id": scan.id,
                    "organiser_id": principal.organiser_id,
                    "event_id": event_id,
                    "ticket_id": ticket.id if ticket is not None and known else None,
                    "staff_id": principal.staff_id,
                    "outcome": outcome,
                    "scanned_at": at,
                    "offline": scan.offline,
                },
            )
            return result


async def _event(session: AsyncSession, event_id: UUID) -> Event:
    event = await session.scalar(select(Event).where(Event.id == event_id, Event.status != "draft"))
    if event is None:
        raise NotFoundError("no such event")
    return event
