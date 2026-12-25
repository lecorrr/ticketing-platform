"""Comparing our books with the providers' own lists of payments.

Callbacks and status requests find almost everything. This finds the rest: a payment whose every
callback was lost and which was given up, a refund somebody made by hand in the provider's
cabinet, an amount that is not the same on both sides. What can be put right by the usual path is;
everything else is reported to a person, and nothing is "corrected" in the ledger.
"""

import logging
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import datetime, timedelta
from enum import StrEnum
from uuid import UUID

from ticketing.core.payments import PaymentStatus, Provider, RefundStatus
from ticketing.db import payments, people
from ticketing.db.models import Payment
from ticketing.db.session import Database
from ticketing.providers.contract import PaymentProvider, Settled
from ticketing.services.settlement import Settlement
from ticketing.telemetry import Metrics

log = logging.getLogger(__name__)

# A payment at midnight can be yesterday's on one side and today's on the other.
_MARGIN = timedelta(hours=2)


class Kind(StrEnum):
    UNKNOWN_HERE = "unknown_here"  # the provider has money for something we never asked for
    MISSED = "missed"  # we did not know that it succeeded, and now we do
    UNKNOWN_THERE = "unknown_there"  # we think it succeeded and the provider does not list it
    OTHER_AMOUNT = "other_amount"
    OTHER_REFUND = "other_refund"


@dataclass(frozen=True, slots=True)
class Difference:
    kind: Kind
    provider: Provider
    provider_ref: str
    payment_id: UUID | None = None
    ours_kop: int | None = None
    theirs_kop: int | None = None


class Reconciliation:
    def __init__(
        self,
        *,
        database: Database,
        providers: Mapping[Provider, PaymentProvider],
        settlement: Settlement,
        metrics: Metrics,
        clock: Callable[[], datetime],
    ) -> None:
        self._database = database
        self._providers = providers
        self._settlement = settlement
        self._metrics = metrics
        self._clock = clock

    async def last_two_days(self) -> list[Difference]:
        """Up to an hour ago, so that nothing is still under way, and two days although it runs
        every night, so that a night on which it did not run is made up for."""
        until = self._clock() - timedelta(hours=1)
        return await self.compare(until - timedelta(days=2), until)

    async def compare(self, since: datetime, until: datetime) -> list[Difference]:
        found = []
        for name, provider in self._providers.items():
            differences = await self._compare(name, provider, since, until)
            self._metrics.differences.labels(name).set(len(differences))
            for item in differences:
                log.error(
                    "our books and the provider's differ",
                    extra={
                        "kind": item.kind,
                        "provider": item.provider,
                        "provider_ref": item.provider_ref,
                        "payment_id": item.payment_id,
                        "ours_kop": item.ours_kop,
                        "theirs_kop": item.theirs_kop,
                    },
                )
            found += differences
        return found

    async def _compare(
        self, name: Provider, provider: PaymentProvider, since: datetime, until: datetime
    ) -> list[Difference]:
        theirs = await provider.settled(since - _MARGIN, until + _MARGIN)
        differences = [
            difference
            for line in theirs
            if (difference := await self._look_up(name, provider, line)) is not None
        ]
        listed = {line.payment_id for line in theirs}
        async with self._database.as_nobody() as session:
            organisers = await people.all_organisers(session)
        for organiser_id in organisers:
            async with self._database.as_organiser(organiser_id) as session:
                ours = await payments.succeeded_between(session, name, since, until)
            differences += [
                Difference(
                    Kind.UNKNOWN_THERE,
                    name,
                    payment.provider_ref or "",
                    payment.id,
                    ours_kop=payment.amount_kop,
                )
                for payment in ours
                if payment.id not in listed
            ]
        return differences

    async def _look_up(
        self, name: Provider, provider: PaymentProvider, line: Settled
    ) -> Difference | None:
        organiser_id = None
        if line.payment_id is not None:
            async with self._database.as_nobody() as session:
                organiser_id = await payments.organiser_of_payment(session, line.payment_id)
        if line.payment_id is None or organiser_id is None:
            return Difference(
                Kind.UNKNOWN_HERE, name, line.provider_ref, theirs_kop=line.amount_kop
            )
        payment, refunded, in_flight = await self._ours(organiser_id, line.payment_id)
        if payment.status != PaymentStatus.SUCCEEDED:
            report = await provider.report(payment.id, line.provider_ref)
            if report is not None and await self._settlement.apply(report):
                return Difference(
                    Kind.MISSED, name, line.provider_ref, payment.id, theirs_kop=line.amount_kop
                )
            return None
        if payment.amount_kop != line.amount_kop:
            kind, ours, theirs = Kind.OTHER_AMOUNT, payment.amount_kop, line.amount_kop
        elif refunded != line.refunded_kop and not in_flight:
            kind, ours, theirs = Kind.OTHER_REFUND, refunded, line.refunded_kop
        else:
            return None
        return Difference(kind, name, line.provider_ref, payment.id, ours, theirs)

    async def _ours(self, organiser_id: UUID, payment_id: UUID) -> tuple[Payment, int, bool]:
        """The payment, what went back of it by our books, and whether more is on its way."""
        async with self._database.as_organiser(organiser_id) as session:
            payment = await payments.find(session, payment_id)
            if payment is None:
                raise RuntimeError(f"payment {payment_id} disappeared")
            refunds = await payments.refunds_of_payment(session, payment_id)
        done = sum(r.tickets_kop + r.fee_kop for r in refunds if r.status == RefundStatus.SUCCEEDED)
        return payment, done, any(r.status == RefundStatus.SENT for r in refunds)
