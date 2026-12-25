"""Holding places for a buyer, and letting them go."""

import json
import logging
import random
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta
from hashlib import sha256
from uuid import UUID

from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from ticketing.core.access import Principal
from ticketing.core.errors import (
    BusyError,
    BuyerLimitError,
    ConflictError,
    InvalidRequestError,
    NotFoundError,
    PlacesTakenError,
    SaleClosedError,
    SoldOutError,
    TicketingError,
    UnavailableError,
)
from ticketing.core.ids import new_order_number
from ticketing.core.money import service_fee
from ticketing.core.orders import HOLDING, OrderStatus, become
from ticketing.core.plan import choose_together
from ticketing.db import letters, orders, payments, places, receipts
from ticketing.db.models import Event, FiscalReceipt, Order, Payment, Refund
from ticketing.db.orders import Line
from ticketing.db.places import PricedPlace
from ticketing.db.session import Database, violated
from ticketing.security.tokens import Pass
from ticketing.services.owners import Owners
from ticketing.services.waiting import WaitingService
from ticketing.store.live import LiveMap
from ticketing.telemetry import Metrics

log = logging.getLogger(__name__)

# Among this many good choices one is taken at random. If everybody were offered the very best
# seats, everybody would be fighting for the same two.
_CANDIDATES = 12
_TRIES = 6
_NUMBER_TRIES = 3


@dataclass(frozen=True, slots=True)
class OrderRequest:
    """Either the places by number, or how many side by side in a zone."""

    event_id: UUID
    email: str
    buyer_name: str
    language: str
    idempotency_key: UUID
    places: tuple[int, ...] = ()
    zone_id: UUID | None = None
    quantity: int = 0

    def __post_init__(self) -> None:
        if bool(self.places) == bool(self.zone_id):
            raise InvalidRequestError("ask for places by number or for a zone, one of the two")
        if len(set(self.places)) != len(self.places):
            raise InvalidRequestError("a place is named twice")
        if self.zone_id is not None and self.quantity < 1:
            raise InvalidRequestError("say how many places")

    @property
    def size(self) -> int:
        return len(self.places) or self.quantity

    def fingerprint(self) -> bytes:
        """Tells a repeated request from another one that came with the same key by mistake."""
        content = [
            sorted(self.places),
            str(self.zone_id),
            self.quantity,
            self.email,
            self.buyer_name,
            self.language,
        ]
        return sha256(json.dumps(content).encode()).digest()


@dataclass(frozen=True, slots=True)
class OrderView:
    order: Order
    event: Event
    hall: str
    city: str
    address: str
    lines: list[Line]
    payments: list[Payment]


class OrderService:
    def __init__(
        self,
        *,
        database: Database,
        owners: Owners,
        waiting: WaitingService,
        live: LiveMap,
        metrics: Metrics,
        clock: Callable[[], datetime],
        hold: timedelta,
    ) -> None:
        self._database = database
        self._owners = owners
        self._waiting = waiting
        self._live = live
        self._metrics = metrics
        self._clock = clock
        self._hold = hold
        self._shuffle = random.SystemRandom().shuffle

    async def make(self, request: OrderRequest, pass_token: str | None) -> Order:
        """Hold the places for this buyer, all of them or none."""
        try:
            order = await self._make(request, pass_token)
        except TicketingError as error:
            self._metrics.holds.labels(error.code).inc()
            raise
        self._metrics.holds.labels("held").inc()
        return order

    async def _make(self, request: OrderRequest, pass_token: str | None) -> Order:
        organiser_id = await self._owners.of_event(request.event_id)
        for _ in range(_NUMBER_TRIES):
            try:
                order, visitor_pass, taken = await self._hold_places(
                    request, organiser_id, pass_token
                )
            except IntegrityError as error:
                name = violated(error)
                if name == "orders_one_live_per_pass":
                    raise ConflictError("there is an order with this pass already") from error
                # The same request arrived twice and the other one was faster, or the random
                # order number exists. Either way the second look settles it.
                if name not in {"orders_one_per_idempotency_key", "orders_one_per_number"}:
                    raise
                continue
            await self._live.announce(request.event_id, taken=taken)
            if visitor_pass is not None:
                await self._leave_room(visitor_pass)
            return order
        raise UnavailableError("the order could not be written down; try again")

    async def _hold_places(
        self, request: OrderRequest, organiser_id: UUID, pass_token: str | None
    ) -> tuple[Order, Pass | None, list[int]]:
        now = self._clock()
        async with self._database.as_organiser(organiser_id) as session:
            # First of all, so that a request sent twice at once waits here for its twin and then
            # finds the order. Otherwise it would find its own places taken.
            await places.lock_buyer(session, request.event_id, request.email)
            made = await orders.by_idempotency_key(
                session, request.event_id, request.idempotency_key
            )
            if made is not None:
                if made.request_hash != request.fingerprint():
                    raise InvalidRequestError("this idempotency key was used for another request")
                return made, None, []
            event = await session.get(Event, request.event_id)
            if event is None:
                raise NotFoundError("no such event")
            _refuse_closed(event, now)
            visitor_pass = self._waiting.check_pass(event, pass_token)
            await self._refuse_too_many(session, event, request)
            chosen = await self._choose(session, request)
            order = _order_for(request, event, chosen, visitor_pass, now + self._hold)
            order.created_at = now
            session.add(order)
            await session.flush()
            numbers = [place.place for place in chosen]
            await orders.add_items(
                session,
                [
                    {
                        "order_id": order.id,
                        "event_id": event.id,
                        "place": place.place,
                        "organiser_id": organiser_id,
                        "price_kop": place.price_kop,
                        "fee_kop": service_fee(place.price_kop, event.fee_bps),
                    }
                    for place in chosen
                ],
            )
            await places.give_to(session, event.id, numbers, order_id=order.id, status="held")
            self._metrics.places.labels("held").inc(len(numbers))
            return order, visitor_pass, numbers

    async def _refuse_too_many(
        self, session: AsyncSession, event: Event, request: OrderRequest
    ) -> None:
        """Exact only under the buyer's lock, which the caller holds."""
        has = await orders.places_of_buyer(session, event.id, request.email)
        if has + request.size > event.max_places:
            raise BuyerLimitError(f"one buyer can have at most {event.max_places} places")

    async def _choose(self, session: AsyncSession, request: OrderRequest) -> list[PricedPlace]:
        """Lock the places asked for, or fail without waiting for anybody."""
        if request.zone_id is None:
            chosen = await places.lock_free(session, request.event_id, request.places)
            if missing := set(request.places) - {place.place for place in chosen}:
                raise PlacesTakenError(sorted(missing))
            return chosen
        kind = await places.kind_of_zone(session, request.event_id, request.zone_id)
        if kind is None:
            raise NotFoundError("no such zone")
        if kind == "standing":
            chosen = await places.lock_standing(
                session, request.event_id, request.zone_id, request.quantity
            )
            if len(chosen) < request.quantity:
                raise SoldOutError("not enough places are free in this zone")
            return chosen
        return await self._choose_together(session, request.event_id, request.zone_id, request.size)

    async def _choose_together(
        self, session: AsyncSession, event_id: UUID, zone_id: UUID, quantity: int
    ) -> list[PricedPlace]:
        free = await places.free_in_zone(session, event_id, zone_id)
        candidates = choose_together(free, quantity, candidates=_CANDIDATES)
        self._shuffle(candidates)
        for candidate in candidates[:_TRIES]:
            chosen = await places.lock_free(session, event_id, candidate)
            if len(chosen) == quantity:
                return chosen
        if candidates:
            raise BusyError("these places are being bought right now; try again")
        raise SoldOutError(f"no {quantity} places side by side are free in this zone")

    async def _leave_room(self, visitor_pass: Pass) -> None:
        try:
            await self._waiting.leave(visitor_pass)
        except UnavailableError:
            log.warning("a waiting room slot was not given back; it will run out by itself")

    async def view(self, order_id: UUID) -> OrderView:
        organiser_id = await self._owners.of_order(order_id)
        async with self._database.as_organiser(organiser_id) as session:
            return await read_order(session, order_id)

    async def page(
        self,
        principal: Principal,
        event_id: UUID,
        *,
        before: UUID | None,
        how_many: int,
    ) -> list[Order]:
        async with self._database.as_organiser(principal.organiser_id) as session:
            if await session.get(Event, event_id) is None:
                raise NotFoundError("no such event")
            return await orders.orders_page(session, event_id, before=before, how_many=how_many)

    async def of_buyer(
        self, principal: Principal, email: str, *, before: UUID | None, how_many: int
    ) -> list[Order]:
        async with self._database.as_organiser(principal.organiser_id) as session:
            return await orders.orders_of_buyer(session, email, before=before, how_many=how_many)

    async def own(
        self, principal: Principal, order_id: UUID
    ) -> tuple[OrderView, list[Refund], list[FiscalReceipt]]:
        async with self._database.as_organiser(principal.organiser_id) as session:
            return (
                await read_order(session, order_id),
                await payments.refunds_of(session, order_id),
                await receipts.of_order(session, order_id),
            )

    async def id_by_number(self, principal: Principal, number: str) -> UUID:
        async with self._database.as_organiser(principal.organiser_id) as session:
            order = await orders.by_number(session, number)
        if order is None:
            raise NotFoundError("no such order")
        return order.id

    async def send_tickets_again(self, principal: Principal, order_id: UUID) -> None:
        async with self._database.as_organiser(principal.organiser_id) as session:
            order = await orders.find(session, order_id)
            if order is None:
                raise NotFoundError("no such order")
            if order.status != OrderStatus.PAID:
                raise ConflictError(f"this order is {order.status}; it has no tickets to send")
            await letters.write(
                session, "tickets", organiser_id=principal.organiser_id, about_id=order_id
            )

    async def cancel(self, order_id: UUID) -> None:
        """The buyer changed their mind before paying."""
        organiser_id = await self._owners.of_order(order_id)
        async with self._database.as_organiser(organiser_id) as session:
            order = await orders.find(session, order_id, lock=True)
            if order is None or order.status == OrderStatus.CANCELLED:
                return
            freed = await self._let_go(session, order, OrderStatus.CANCELLED)
        await self._live.announce(order.event_id, freed=freed)

    async def expire_due(self, *, how_many: int = 500) -> int:
        """Free the places of everybody who took too long. Returns how many orders that were."""
        async with self._database.as_nobody() as session:
            due = await orders.due_to_expire(session, how_many=how_many)
        expired = 0
        for organiser_id, order_id in due:
            expired += await self.expire(organiser_id, order_id)
        return expired

    async def expire(self, organiser_id: UUID, order_id: UUID) -> bool:
        async with self._database.as_organiser(organiser_id) as session:
            order = await orders.find(session, order_id, lock=True)
            # It may have been paid since it was found.
            if (
                order is None
                or OrderStatus(order.status) not in HOLDING
                or order.hold_expires_at is None
                or order.hold_expires_at > self._clock()
            ):
                return False
            freed = await self._let_go(session, order, OrderStatus.EXPIRED)
        await self._live.announce(order.event_id, freed=freed)
        return True

    async def _let_go(self, session: AsyncSession, order: Order, status: OrderStatus) -> list[int]:
        order.status = become(OrderStatus(order.status), status)
        order.hold_expires_at = None
        freed = await places.free(session, order.id)
        self._metrics.places.labels("freed").inc(len(freed))
        return freed


async def read_order(session: AsyncSession, order_id: UUID) -> OrderView:
    found = await orders.with_event(session, order_id)
    if found is None:
        raise NotFoundError("no such order")
    order, event, hall = found
    return OrderView(
        order=order,
        event=event,
        hall=hall.name,
        city=hall.city,
        address=hall.address,
        lines=await orders.lines(session, order_id),
        payments=await orders.payments_of(session, order_id),
    )


def _refuse_closed(event: Event, now: datetime) -> None:
    if event.status != "published":
        raise SaleClosedError("this event is cancelled")
    if now < event.sale_opens_at:
        raise SaleClosedError("the sale has not opened yet")
    if now >= event.sale_closes_at:
        raise SaleClosedError("the sale is over")


def _order_for(
    request: OrderRequest,
    event: Event,
    chosen: list[PricedPlace],
    visitor_pass: Pass | None,
    hold_expires_at: datetime,
) -> Order:
    return Order(
        organiser_id=event.organiser_id,
        event_id=event.id,
        number=new_order_number(),
        status=OrderStatus.RESERVED,
        email=request.email,
        buyer_name=request.buyer_name,
        language=request.language,
        tickets_kop=sum(place.price_kop for place in chosen),
        fee_kop=sum(service_fee(place.price_kop, event.fee_bps) for place in chosen),
        hold_expires_at=hold_expires_at,
        idempotency_key=request.idempotency_key,
        request_hash=request.fingerprint(),
        pass_id=visitor_pass.pass_id if visitor_pass else None,
    )
