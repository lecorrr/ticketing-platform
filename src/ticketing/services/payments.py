"""Starting payments, and finding out what became of them."""

import logging
from collections.abc import Callable, Mapping
from datetime import datetime, timedelta
from uuid import UUID

from ticketing.core.errors import (
    AuthenticationError,
    ConflictError,
    InvalidRequestError,
    NotFoundError,
    ProviderRejectedError,
    TicketingError,
)
from ticketing.core.orders import HOLDING, OrderStatus, become
from ticketing.core.payments import (
    FINAL,
    PayForm,
    PaymentReport,
    PaymentStatus,
    Provider,
)
from ticketing.core.retry import backoff
from ticketing.db import events, orders, payments
from ticketing.db.models import Order, Payment
from ticketing.db.outbox import Topic, announce
from ticketing.db.payments import Callback
from ticketing.db.session import Database
from ticketing.providers.contract import NewPayment, PaymentProvider
from ticketing.services.links import Links
from ticketing.services.settlement import Settlement
from ticketing.telemetry import Metrics

log = logging.getLogger(__name__)

# The provider is told to stop taking the money this long before the places are let go.
_MARGIN = timedelta(minutes=2)
# However often a buyer starts over, the places are not held for longer than this in all.
_LONGEST_HOLD = timedelta(minutes=45)
_FIRST_CHECK = timedelta(minutes=2)
# A declined card is not among them: another one may work on the same page.
_NO_NEWS_EXPECTED = FINAL - {PaymentStatus.FAILED}


class PaymentService:
    def __init__(
        self,
        *,
        database: Database,
        providers: Mapping[Provider, PaymentProvider],
        settlement: Settlement,
        links: Links,
        metrics: Metrics,
        clock: Callable[[], datetime],
        callback_url: str,
        time_to_pay: timedelta,
    ) -> None:
        self._database = database
        self._providers = providers
        self._settlement = settlement
        self._links = links
        self._metrics = metrics
        self._clock = clock
        self._callback_url = callback_url
        self._time_to_pay = time_to_pay

    def _provider(self, name: Provider) -> PaymentProvider:
        try:
            return self._providers[name]
        except KeyError:
            raise InvalidRequestError(f"{name} is not set up here") from None

    @property
    def available(self) -> list[Provider]:
        return sorted(self._providers)

    async def start(self, organiser_id: UUID, order_id: UUID, name: Provider) -> PayForm:
        """Send the buyer to the provider. Pressing the button twice opens the same payment."""
        provider = self._provider(name)
        order, payment, title = await self._open(organiser_id, order_id, name)
        if payment.page_url is not None:
            return PayForm("GET", payment.page_url, {})
        started = await provider.start(self._new_payment(order, payment, title))
        async with self._database.as_organiser(organiser_id) as session:
            first = await payments.remember_page(
                session,
                payment.id,
                provider_ref=started.provider_ref,
                page_url=started.page_url,
            )
            if not first and started.page_url is not None:
                current = await payments.find(session, payment.id)
                if current is not None and current.page_url is not None:
                    return PayForm("GET", current.page_url, {})
        return started.form

    async def _open(
        self, organiser_id: UUID, order_id: UUID, name: Provider
    ) -> tuple[Order, Payment, str]:
        now = self._clock()
        async with self._database.as_organiser(organiser_id) as session:
            order = await orders.find(session, order_id, lock=True)
            if order is None:
                raise NotFoundError("no such order")
            if OrderStatus(order.status) not in HOLDING or order.hold_expires_at is None:
                raise ConflictError(f"this order is {order.status}; there is nothing to pay")
            if order.hold_expires_at <= now:
                raise ConflictError("the time to pay is over; choose places again")
            found = await events.event_with_hall(session, order.event_id)
            if found is None or found[0].status != "published":
                raise ConflictError("this event is cancelled")
            order.status = become(OrderStatus(order.status), OrderStatus.AWAITING_PAYMENT)
            order.hold_expires_at = max(
                order.hold_expires_at,
                min(now + self._time_to_pay + _MARGIN, order.created_at + _LONGEST_HOLD),
            )
            payment = await payments.open_payment(session, order.id, name)
            if payment is None:
                payment = Payment(
                    organiser_id=organiser_id,
                    order_id=order.id,
                    provider=name,
                    amount_kop=order.total_kop,
                    next_check_at=now + _FIRST_CHECK,
                )
                session.add(payment)
                await session.flush()
            return order, payment, found[0].title

    def _new_payment(self, order: Order, payment: Payment, title: str) -> NewPayment:
        if order.hold_expires_at is None:
            raise RuntimeError("an order that is being paid has no time limit")
        now = self._clock()
        ending = "квитки" if order.language == "uk" else "tickets"
        return NewPayment(
            payment_id=payment.id,
            amount_kop=payment.amount_kop,
            description=f"{title[:150]}, {ending}, {order.number}",
            language=order.language,
            return_url=self._links.order(order.id),
            callback_url=f"{self._callback_url}/v1/callbacks/{payment.provider}",
            pay_until=order.hold_expires_at - _MARGIN,
            now=now,
        )

    async def accept_callback(
        self, name: Provider, body: bytes, headers: Mapping[str, str]
    ) -> None:
        """Check who sent it, write it down, and say thank you. The work is done later: a provider
        that waits too long for an answer sends the callback again."""
        try:
            signed_body = await self._provider(name).signed_body(body, headers)
        except AuthenticationError:
            self._metrics.callbacks.labels(name, "forged").inc()
            log.warning("a callback with a wrong signature", extra={"provider": name})
            raise
        async with self._database.as_nobody() as session:
            new = await payments.keep_callback(session, name, signed_body)
            if new:
                await announce(session, Topic.HANDLE_CALLBACKS)
        self._metrics.callbacks.labels(name, "new" if new else "repeated").inc()

    async def handle_callbacks(self) -> int:
        """Work through what the providers have sent. A callback stays locked while it is worked
        on, so that several workers share them out instead of waiting for each other."""
        handled = after = 0
        while True:
            async with self._database.as_nobody() as session:
                callback = await payments.take_callback(session, after=after)
                if callback is None:
                    return handled
                after = callback.id
                if await self._handle(callback):
                    await payments.callback_handled(session, callback.id)
                    handled += 1

    async def _handle(self, callback: Callback) -> bool:
        """In a transaction of its own. If this process dies between the two, somebody else reads
        the callback again and finds nothing new in it."""
        try:
            report = self._provider(Provider(callback.provider)).read(callback.body)
            await self._settlement.apply(report)
        except ProviderRejectedError as error:
            # It is signed and still no payment of ours. A person has to look; it stays readable.
            log.error(
                "a callback that makes no sense",
                extra={"callback_id": callback.id, "problem": str(error)},
            )
        except Exception:
            # The next sweep tries this one again. Until then it must not stop those behind it.
            log.exception("a callback was not handled", extra={"callback_id": callback.id})
            return False
        return True

    async def ask_soon(self, organiser_id: UUID, order_id: UUID) -> None:
        """Somebody has been to a provider's page for this order and we have heard nothing."""
        async with self._database.as_organiser(organiser_id) as session:
            for payment_id in await payments.may_have_succeeded(session, order_id):
                await announce(
                    session,
                    Topic.CHECK_PAYMENT,
                    organiser_id=organiser_id,
                    object_id=payment_id,
                )

    async def check_due(self, *, how_many: int = 200) -> int:
        """Ask about payments whose provider has been silent for too long."""
        async with self._database.as_nobody() as session:
            due = await payments.due_for_check(session, how_many=how_many)
        checked = 0
        for organiser_id, payment_id in due:
            try:
                await self.check(organiser_id, payment_id)
                checked += 1
            except TicketingError as error:
                log.warning(
                    "a payment could not be checked",
                    extra={"payment_id": payment_id, "problem": str(error)},
                )
        return checked

    async def check(self, organiser_id: UUID, payment_id: UUID) -> None:
        now = self._clock()
        async with self._database.as_organiser(organiser_id) as session:
            payment = await payments.find(session, payment_id, lock=True)
            if payment is None or PaymentStatus(payment.status) in _NO_NEWS_EXPECTED:
                return
            order = await orders.find(session, payment.order_id)
            declined = payment.status == PaymentStatus.FAILED
            if not declined:
                # Put off first: if this process dies or the provider is down, somebody asks later.
                payment.checks += 1
                wait = backoff(payment.checks, first_s=60, longest_s=900, jitter=lambda: 0)
                payment.next_check_at = now + wait
        provider = self._provider(Provider(payment.provider))
        report = await provider.report(payment.id, payment.provider_ref)
        if report is not None:
            await self._settlement.apply(report)
            if declined or report.status in FINAL:
                return
        # Nobody has paid. Once the places are gone and the provider has had time to finish what
        # was under way, there is nothing left to wait for.
        still_holding = order is not None and OrderStatus(order.status) in HOLDING
        if not still_holding and now > payment.created_at + 2 * _LONGEST_HOLD:
            await self._settlement.apply(
                PaymentReport(
                    provider=Provider(payment.provider),
                    payment_id=payment.id,
                    provider_ref=payment.provider_ref or f"none:{payment.id}",
                    status=PaymentStatus.EXPIRED,
                    amount_kop=payment.amount_kop,
                )
            )
