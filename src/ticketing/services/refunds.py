"""Giving money back.

Neither provider lets us name a refund so that sending it twice is harmless. So a refund whose
answer got lost is never simply sent again. First the provider is asked how much of the payment
has gone back by now, and that is compared with our books. For the comparison to mean anything,
one payment has at most one refund under way at a time.
"""

from collections.abc import Callable, Sequence
from datetime import datetime
from uuid import UUID

from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from ticketing.core.access import Principal
from ticketing.core.errors import (
    ConflictError,
    InvalidRequestError,
    NotFoundError,
)
from ticketing.core.orders import OrderStatus, become
from ticketing.core.payments import RefundReason, RefundStatus
from ticketing.db import orders, payments, people, places
from ticketing.db.models import Order, Refund
from ticketing.db.outbox import Topic, announce
from ticketing.db.session import Database, violated
from ticketing.store.live import LiveMap


class RefundService:
    def __init__(
        self,
        *,
        database: Database,
        live: LiveMap,
        clock: Callable[[], datetime],
    ) -> None:
        self._database = database
        self._live = live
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
