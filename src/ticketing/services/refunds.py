"""Giving money back.

Neither provider lets us name a refund so that sending it twice is harmless. So a refund whose
answer got lost is never simply sent again. First the provider is asked how much of the payment
has gone back by now, and that is compared with our books. For the comparison to mean anything,
one payment has at most one refund under way at a time.
"""

import logging
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from uuid import UUID

from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from ticketing.core import ledger
from ticketing.core.access import Principal
from ticketing.core.errors import (
    ConflictError,
    InvalidRequestError,
    NotFoundError,
    ProviderRejectedError,
    ProviderUnavailableError,
)
from ticketing.core.ledger import Booking
from ticketing.core.orders import OrderStatus, become
from ticketing.core.payments import PaymentReport, Provider, RefundReason, RefundStatus
from ticketing.core.retry import backoff
from ticketing.db import letters, orders, payments, people, places, receipts
from ticketing.db.models import Order, Payment, Refund
from ticketing.db.outbox import Topic, announce
from ticketing.db.session import Database, violated
from ticketing.providers.contract import PaymentProvider, RefundRequest
from ticketing.store.live import LiveMap
from ticketing.telemetry import Metrics

log = logging.getLogger(__name__)

_ASK_AGAIN = timedelta(minutes=1)
_OPEN = frozenset({RefundStatus.REQUESTED, RefundStatus.SENT})


@dataclass(frozen=True, slots=True)
class _Attempt:
    refund: Refund
    payment: Payment
    # It was sent before, and nobody knows how that ended.
    in_doubt: bool
    refunded_before_kop: int


class RefundService:
    def __init__(
        self,
        *,
        database: Database,
        providers: Mapping[Provider, PaymentProvider],
        live: LiveMap,
        metrics: Metrics,
        clock: Callable[[], datetime],
    ) -> None:
        self._database = database
        self._providers = providers
        self._live = live
        self._metrics = metrics
        self._clock = clock

    async def request(
        self,
        principal: Principal,
        order_id: UUID,
        *,
        wanted: Sequence[int] | None,
        idempotency_key: UUID,
    ) -> Refund:
        """Take back some tickets of a paid order, or all of them. The tickets are worthless and
        the places on sale again at once; the money follows."""
        try:
            async with self._database.as_organiser(principal.organiser_id) as session:
                order = await orders.find(session, order_id, lock=True)
                if order is None:
                    raise NotFoundError("no such order")
                made = await payments.refund_by_key(session, order_id, idempotency_key)
                if made is not None:
                    if wanted is not None and sorted(wanted) != sorted(made.places):
                        raise InvalidRequestError("this key was used for another refund")
                    return made
                refund, freed = await self._take_back(
                    session,
                    order,
                    wanted,
                    reason=RefundReason.BUYER_REQUEST,
                    by=principal.staff_id,
                    key=idempotency_key,
                )
        except IntegrityError as error:
            if violated(error) == "payments_refund_within_amount":
                raise ConflictError("more would go back than was paid") from error
            raise
        await self._live.announce(order.event_id, freed=freed)
        return refund

    async def _take_back(
        self,
        session: AsyncSession,
        order: Order,
        wanted: Sequence[int] | None,
        *,
        reason: RefundReason,
        by: UUID | None,
        key: UUID | None,
    ) -> tuple[Refund, list[int]]:
        payment = await payments.the_one_that_bought(session, order.id)
        if order.status != OrderStatus.PAID or payment is None:
            raise ConflictError(f"this order is {order.status}; there is nothing to refund")
        # Whoever is inside has had the evening, unless there was none.
        statuses = {"valid", "used"} if reason is RefundReason.EVENT_CANCELLED else {"valid"}
        lines = {line.place: line for line in await orders.lines(session, order.id)}
        chosen = sorted(
            wanted
            if wanted is not None
            else [place for place, line in lines.items() if line.ticket_status in statuses]
        )
        voided = await orders.void_tickets(
            session, order.id, chosen, statuses=statuses, now=self._clock()
        )
        if not chosen or voided != chosen:
            raise ConflictError("some of these tickets are used, refunded or not in this order")
        freed = await places.free(session, order.id, voided)
        tickets_kop = sum(lines[place].price_kop for place in voided)
        fee_kop = sum(lines[place].fee_kop for place in voided)
        payment.refund_kop += tickets_kop + fee_kop
        refund = Refund(
            organiser_id=order.organiser_id,
            payment_id=payment.id,
            order_id=order.id,
            status=RefundStatus.REQUESTED,
            reason=reason,
            places=voided,
            tickets_kop=tickets_kop,
            fee_kop=fee_kop,
            requested_by=by,
            idempotency_key=key,
            next_attempt_at=self._clock(),
        )
        session.add(refund)
        await session.flush()
        if all(line.ticket_status == "void" or line.place in voided for line in lines.values()):
            order.status = become(OrderStatus(order.status), OrderStatus.REFUNDED)
        await people.record(
            session,
            "refund_requested",
            organiser_id=order.organiser_id,
            staff_id=by,
            object_id=refund.id,
            details={"order": order.number, "reason": reason, "places": voided},
        )
        await announce(
            session, Topic.SEND_REFUND, organiser_id=order.organiser_id, object_id=refund.id
        )
        return refund, freed

    async def send_due(self, *, how_many: int = 200) -> int:
        async with self._database.as_nobody() as session:
            due = await payments.refunds_due(session, how_many=how_many)
        for organiser_id, refund_id in due:
            await self.send(organiser_id, refund_id)
        return len(due)

    async def send(self, organiser_id: UUID, refund_id: UUID) -> None:
        """Bring one refund a step further. It can be called at any time and any number of times."""
        attempt = await self._begin(organiser_id, refund_id)
        if attempt is None:
            return
        refund, payment = attempt.refund, attempt.payment
        provider = self._providers[Provider(payment.provider)]
        try:
            if attempt.in_doubt:
                report = await provider.report(payment.id, payment.provider_ref)
                if report is None:
                    raise ProviderUnavailableError("the provider does not know the payment")
                status = _found_in(report, refund, attempt.refunded_before_kop)
            else:
                status = None
            if status is None:
                status = await provider.refund(
                    RefundRequest(
                        refund_id=refund.id,
                        payment_id=payment.id,
                        provider_ref=payment.provider_ref or "",
                        amount_kop=refund.tickets_kop + refund.fee_kop,
                    )
                )
        except ProviderUnavailableError as error:
            log.warning(
                "a refund has no answer yet",
                extra={"refund_id": refund.id, "problem": str(error)},
            )
            return
        except ProviderRejectedError as error:
            await self._finish(organiser_id, refund_id, RefundStatus.FAILED, str(error))
            return
        if status is not RefundStatus.SENT:
            failure = "refused by the provider" if status is RefundStatus.FAILED else None
            await self._finish(organiser_id, refund_id, status, failure)

    async def _begin(self, organiser_id: UUID, refund_id: UUID) -> _Attempt | None:
        """Write down that it is about to be sent, before it is. After a crash the next attempt
        then knows that this one may have gone through."""
        now = self._clock()
        async with self._database.as_organiser(organiser_id) as session:
            refund = await payments.find_refund(session, refund_id)
            if refund is None:
                return None
            payment = await payments.find(session, refund.payment_id, lock=True)
            refund = await payments.find_refund(session, refund_id, lock=True)
            if refund is None or payment is None or RefundStatus(refund.status) not in _OPEN:
                return None
            in_doubt = refund.status == RefundStatus.SENT
            if in_doubt and refund.next_attempt_at is not None and refund.next_attempt_at > now:
                return None  # another worker is at it right now
            if not in_doubt and await payments.another_in_flight(session, refund):
                refund.next_attempt_at = now + _ASK_AGAIN
                return None
            refund.status = RefundStatus.SENT
            refund.attempts += 1
            wait = backoff(refund.attempts, first_s=60, longest_s=3600, jitter=lambda: 0)
            refund.next_attempt_at = now + wait
            before = await payments.refunded_before(session, refund)
            return _Attempt(refund, payment, in_doubt, before)

    async def _finish(
        self, organiser_id: UUID, refund_id: UUID, status: RefundStatus, failure: str | None
    ) -> None:
        async with self._database.as_organiser(organiser_id) as session:
            found = await payments.find_refund(session, refund_id)
            if found is None:
                return
            # The order first, as everywhere. What is written below points to the order and to the
            # payment and so locks them too, but later than whoever needs them for something else.
            order = await orders.find(session, found.order_id, lock=True)
            payment = await payments.find(session, found.payment_id, lock=True)
            refund = await payments.find_refund(session, refund_id, lock=True)
            if order is None or payment is None or refund is None:
                raise RuntimeError(f"refund {refund_id} has lost its payment")
            if RefundStatus(refund.status) not in _OPEN:
                return
            refund.status = status
            refund.failure = failure
            refund.next_attempt_at = None
            self._metrics.refunds.labels(payment.provider, status).inc()
            if status is RefundStatus.FAILED:
                # Somebody is owed money and no program can help. The alert goes to a person.
                log.error("a refund failed", extra={"refund_id": refund_id, "problem": failure})
                return
            refund.succeeded_at = self._clock()
            await self._book(session, order, payment, refund)
            await letters.write(session, "refunded", organiser_id=organiser_id, about_id=refund.id)
            if refund.places:
                await receipts.ask_for(
                    session, organiser_id=organiser_id, order_id=order.id, refund_id=refund.id
                )

    async def _book(
        self, session: AsyncSession, order: Order, payment: Payment, refund: Refund
    ) -> None:
        provider = Provider(payment.provider)
        amount = refund.tickets_kop + refund.fee_kop
        kind, entries = (
            (
                Booking.REFUND,
                ledger.refund(provider, tickets_kop=refund.tickets_kop, fee_kop=refund.fee_kop),
            )
            if refund.places
            else (Booking.UNMATCHED_REFUND, ledger.unmatched_refund(provider, amount))
        )
        await payments.book(
            session,
            kind,
            entries,
            payment=payment,
            event_id=order.event_id,
            refund_id=refund.id,
        )

    async def try_again(self, principal: Principal, refund_id: UUID) -> None:
        """After a person has found out why a refund failed and put it right."""
        async with self._database.as_organiser(principal.organiser_id) as session:
            refund = await payments.find_refund(session, refund_id, lock=True)
            if refund is None:
                raise NotFoundError("no such refund")
            if refund.status != RefundStatus.FAILED:
                raise ConflictError(f"this refund is {refund.status}")
            refund.status = RefundStatus.REQUESTED
            refund.next_attempt_at = self._clock()
            await people.record(
                session,
                "refund_tried_again",
                organiser_id=principal.organiser_id,
                staff_id=principal.staff_id,
                object_id=refund.id,
            )
            await announce(
                session,
                Topic.SEND_REFUND,
                organiser_id=principal.organiser_id,
                object_id=refund.id,
            )

    async def refund_cancelled(self) -> int:
        """Look for cancelled events that are not dealt with, in case a message got lost."""
        async with self._database.as_nobody() as session:
            found = await payments.events_to_refund(session)
        return sum([await self.refund_event(*event) for event in found])

    async def refund_event(self, organiser_id: UUID, event_id: UUID) -> int:
        """Give everybody their money back. Each order is a transaction of its own, so wherever
        this stops, the next run goes on from there. Returns how many orders were dealt with."""
        done, last = 0, UUID(int=0)
        while True:
            async with self._database.as_organiser(organiser_id) as session:
                batch = await orders.unsettled_of_event(session, event_id, after=last, how_many=200)
            if not batch:
                return done
            for order_id in batch:
                try:
                    await self._refund_cancelled_order(organiser_id, order_id)
                    done += 1
                except Exception:
                    # The others get their money all the same. The next sweep tries this one again,
                    # and the alert on logged errors brings a person.
                    log.exception(
                        "an order of a cancelled event is stuck", extra={"order_id": order_id}
                    )
            last = batch[-1]

    async def _refund_cancelled_order(self, organiser_id: UUID, order_id: UUID) -> None:
        async with self._database.as_organiser(organiser_id) as session:
            order = await orders.find(session, order_id, lock=True)
            if order is None:
                return
            if order.status in {OrderStatus.RESERVED, OrderStatus.AWAITING_PAYMENT}:
                # Money that is still on its way will be sent back when it comes.
                order.status = become(OrderStatus(order.status), OrderStatus.CANCELLED)
                order.hold_expires_at = None
                await places.free(session, order.id)
            elif order.status == OrderStatus.PAID:
                await self._take_back(
                    session, order, None, reason=RefundReason.EVENT_CANCELLED, by=None, key=None
                )
            else:
                return
            await letters.write(
                session, "event_cancelled", organiser_id=organiser_id, about_id=order.id
            )


def _found_in(report: PaymentReport, refund: Refund, before_kop: int) -> RefundStatus | None:
    """What a provider's report says about our refund; None if it never arrived there."""
    for seen in report.refunds:
        if seen.refund_id == refund.id:
            return seen.status
    if report.refunds and all(seen.refund_id is not None for seen in report.refunds):
        return None  # this provider names refunds, and ours is not among them
    amount = refund.tickets_kop + refund.fee_kop
    return RefundStatus.SUCCEEDED if report.refunded_kop >= before_kop + amount else None
