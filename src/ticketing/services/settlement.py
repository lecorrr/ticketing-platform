"""What happens when money arrives. Whatever the order has been through in the meantime, the buyer
ends up with the tickets or with the money, and the ledger says which."""

import logging
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from ticketing.core import ledger
from ticketing.core.ledger import Booking
from ticketing.core.orders import OrderStatus, become
from ticketing.core.payments import (
    FINAL,
    Outcome,
    PaymentReport,
    PaymentStatus,
    Provider,
    RefundReason,
    is_news,
    on_money,
)
from ticketing.db import letters, orders, payments, places, receipts
from ticketing.db.models import Event, Order, Payment, Refund
from ticketing.db.outbox import Topic, announce
from ticketing.db.session import Database
from ticketing.store.live import LiveMap
from ticketing.telemetry import Metrics

log = logging.getLogger(__name__)


@dataclass(slots=True)
class _Changes:
    """What to tell the seat maps once the transaction is through."""

    event_id: UUID
    taken: list[int] = field(default_factory=list)


class Settlement:
    def __init__(
        self,
        *,
        database: Database,
        live: LiveMap,
        metrics: Metrics,
        clock: Callable[[], datetime],
    ) -> None:
        self._database = database
        self._live = live
        self._metrics = metrics
        self._clock = clock

    async def apply(self, report: PaymentReport) -> bool:
        """Take note of what a provider says about a payment. True if it was news.

        Callbacks, status requests and the nightly comparison all end here, so it can be called
        with the same report any number of times, and with an old one after a new one.
        """
        async with self._database.as_nobody() as session:
            organiser_id = await payments.organiser_of_payment(session, report.payment_id)
        if organiser_id is None:
            log.error("a payment nobody knows", extra={"payment_id": report.payment_id})
            return False
        async with self._database.as_organiser(organiser_id) as session:
            changes = await self._apply(session, report)
        if changes is None:
            return False
        await self._live.announce(changes.event_id, taken=changes.taken)
        return True

    async def _apply(self, session: AsyncSession, report: PaymentReport) -> _Changes | None:
        found = await payments.find(session, report.payment_id)
        if found is None or found.provider != report.provider:
            log.error("a payment of another provider", extra={"payment_id": report.payment_id})
            return None
        order = await orders.find(session, found.order_id, lock=True)
        payment = await payments.find(session, report.payment_id, lock=True)
        if order is None or payment is None:
            raise RuntimeError(f"payment {report.payment_id} has lost its order")
        if not is_news(report, known=PaymentStatus(payment.status)):
            return None
        status = report.status
        if status is PaymentStatus.SUCCEEDED and report.refunded_kop >= report.amount_kop:
            # It came and went back before we heard of it. There is nothing left to sell for.
            status = PaymentStatus.FAILED
        self._write_down(payment, report, status)
        self._metrics.payments.labels(payment.provider, status).inc()
        changes = _Changes(order.event_id)
        if status is PaymentStatus.SUCCEEDED:
            await self._settle(session, order, payment, report.amount_kop, changes)
        return changes

    def _write_down(self, payment: Payment, report: PaymentReport, status: PaymentStatus) -> None:
        payment.status = status
        payment.provider_ref = report.provider_ref
        payment.failure = report.failure
        if status in FINAL:
            payment.next_check_at = None
        if status is PaymentStatus.SUCCEEDED:
            payment.succeeded_at = self._clock()

    async def _settle(
        self,
        session: AsyncSession,
        order: Order,
        payment: Payment,
        received_kop: int,
        changes: _Changes,
    ) -> None:
        event = await session.get(Event, order.event_id)
        if event is None:
            raise RuntimeError(f"order {order.id} has no event")
        outcome, reason = on_money(
            OrderStatus(order.status),
            expected_kop=payment.amount_kop,
            received_kop=received_kop,
            event_on=event.status == "published",
        )
        wanted = [item.place for item in await orders.items(session, order.id)]
        if outcome is Outcome.RETAKE and not await self._retake(session, order, wanted):
            outcome = Outcome.REFUND
        self._metrics.outcomes.labels(outcome).inc()
        if outcome is Outcome.REFUND:
            if reason is None:
                raise RuntimeError("money goes back without a reason")
            if received_kop != payment.amount_kop:
                log.error("another amount than asked for", extra={"payment_id": payment.id})
                payment.amount_kop = received_kop
            await self._send_back(session, order, payment, reason)
            return
        await places.give_to(session, event.id, wanted, order_id=order.id, status="sold")
        order.status = become(OrderStatus(order.status), OrderStatus.PAID)
        order.hold_expires_at = None
        order.paid_at = self._clock()
        await orders.issue_tickets(session, order, wanted)
        await payments.book(
            session,
            Booking.SALE,
            ledger.sale(
                Provider(payment.provider), tickets_kop=order.tickets_kop, fee_kop=order.fee_kop
            ),
            payment=payment,
            event_id=event.id,
        )
        await letters.write(session, "tickets", organiser_id=order.organiser_id, about_id=order.id)
        await receipts.ask_for(session, organiser_id=order.organiser_id, order_id=order.id)
        self._metrics.places.labels("sold").inc(len(wanted))
        changes.taken = wanted

    async def _retake(self, session: AsyncSession, order: Order, wanted: list[int]) -> bool:
        """The money came after the hold ran out. If nobody has the places yet, all is well."""
        free = await places.lock_free(session, order.event_id, wanted)
        if len(free) < len(wanted):
            return False
        # Its pass was given back when the hold ran out and may belong to a newer order by now.
        order.pass_id = None
        return True

    async def _send_back(
        self, session: AsyncSession, order: Order, payment: Payment, reason: RefundReason
    ) -> None:
        """All of a payment that bought nothing."""
        await payments.book(
            session,
            Booking.UNMATCHED,
            ledger.unmatched(Provider(payment.provider), payment.amount_kop),
            payment=payment,
            event_id=order.event_id,
        )
        payment.refund_kop = payment.amount_kop
        refund = Refund(
            organiser_id=order.organiser_id,
            payment_id=payment.id,
            order_id=order.id,
            reason=reason,
            tickets_kop=payment.amount_kop,
            fee_kop=0,
            next_attempt_at=self._clock(),
        )
        session.add(refund)
        await session.flush()
        await announce(
            session, Topic.SEND_REFUND, organiser_id=order.organiser_id, object_id=refund.id
        )
        log.warning(
            "money goes back",
            extra={"order_id": order.id, "reason": reason, "refund_id": refund.id},
        )
