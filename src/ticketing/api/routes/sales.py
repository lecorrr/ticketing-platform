"""An organiser's own side: orders, refunds and figures."""

from collections.abc import Sequence
from datetime import date, datetime
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Header, Query, status
from pydantic import Field

from ticketing.api.deps import Allowed, Wired
from ticketing.api.gate import Gated
from ticketing.api.routes.orders import OrderAnswer, order_answer
from ticketing.api.schemas import Answer, Body, Email
from ticketing.core.access import Permission, Principal
from ticketing.core.errors import NotFoundError
from ticketing.core.ids import parse_order_number
from ticketing.core.orders import OrderStatus
from ticketing.db.models import Order

router = APIRouter(prefix="/v1/organiser", tags=["sales"], route_class=Gated)

OrderReader = Annotated[Principal, Depends(Allowed(Permission.ORDERS_READ))]
Refunder = Annotated[Principal, Depends(Allowed(Permission.ORDERS_REFUND))]
ReportReader = Annotated[Principal, Depends(Allowed(Permission.REPORTS_READ))]


class OrderLine(Answer):
    id: UUID
    number: str
    status: OrderStatus
    email: str
    buyer_name: str
    total_kop: int
    created_at: datetime
    paid_at: datetime | None


class OrdersPage(Answer):
    items: list[OrderLine]
    next_cursor: UUID | None


class PaymentLine(Answer):
    id: UUID
    provider: str
    status: str
    amount_kop: int
    refund_kop: int
    provider_ref: str | None
    failure: str | None
    succeeded_at: datetime | None


class RefundLine(Answer):
    id: UUID
    status: str
    reason: str
    places: list[int]
    tickets_kop: int
    fee_kop: int
    failure: str | None
    created_at: datetime
    succeeded_at: datetime | None


class ReceiptLine(Answer):
    id: UUID
    kind: str
    status: str
    fiscal_code: str | None
    failure: str | None


class OwnOrder(OrderAnswer):
    payments: list[PaymentLine]
    refunds: list[RefundLine]
    receipts: list[ReceiptLine]


class OrderSearch(Body):
    """In the body and not in the address, because addresses end up in logs."""

    email: Email
    cursor: UUID | None = None
    limit: Annotated[int, Field(ge=1, le=100)] = 50


class NewRefund(Body):
    # Left out, all tickets of the order that are still valid.
    places: Annotated[list[int], Field(min_length=1, max_length=20)] | None = None


class ZoneLine(Answer):
    zone: str
    price_kop: int
    places: int
    free: int
    held: int
    sold: int
    blocked: int


class DayLine(Answer):
    day: date
    orders: int
    tickets: int
    tickets_kop: int
    fee_kop: int


class SettlementAnswer(Answer):
    sold_kop: int
    refunded_kop: int
    owed_to_organiser_kop: int
    fees_kop: int
    owed_to_buyers_kop: int


class ReportAnswer(Answer):
    zones: list[ZoneLine]
    days: list[DayLine]
    admitted: int
    tickets: int
    settlement: SettlementAnswer


@router.get("/events/{event_id}/orders")
async def orders(
    event_id: UUID,
    principal: OrderReader,
    container: Wired,
    cursor: UUID | None = None,
    limit: Annotated[int, Query(ge=1, le=100)] = 50,
) -> OrdersPage:
    """The newest first."""
    found = await container.orders.page(principal, event_id, before=cursor, how_many=limit)
    return _page(found, limit)


@router.post("/orders/search")
async def search_orders(body: OrderSearch, principal: OrderReader, container: Wired) -> OrdersPage:
    """All orders of one buyer, for somebody on the phone who has lost the letter."""
    found = await container.orders.of_buyer(
        principal, body.email, before=body.cursor, how_many=body.limit
    )
    return _page(found, body.limit)


def _page(found: Sequence[Order], limit: int) -> OrdersPage:
    return OrdersPage(
        items=[OrderLine.model_validate(order) for order in found],
        next_cursor=found[-1].id if len(found) == limit else None,
    )


@router.get("/orders/{order_id}")
async def own_order(order_id: UUID, principal: OrderReader, container: Wired) -> OwnOrder:
    return await _own_order(principal, order_id, container)


@router.get("/orders/by-number/{number}")
async def order_by_number(
    number: Annotated[str, Field(max_length=20)], principal: OrderReader, container: Wired
) -> OwnOrder:
    """As it is read out over the phone: small letters and a missing dash are fine."""
    parsed = parse_order_number(number)
    if parsed is None:
        raise NotFoundError("no such order")
    order_id = await container.orders.id_by_number(principal, parsed)
    return await _own_order(principal, order_id, container)


async def _own_order(principal: Principal, order_id: UUID, container: Wired) -> OwnOrder:
    view, refunds, receipts = await container.orders.own(principal, order_id)
    return OwnOrder(
        **order_answer(view).model_dump(),
        payments=[PaymentLine.model_validate(payment) for payment in view.payments],
        refunds=[RefundLine.model_validate(refund) for refund in refunds],
        receipts=[ReceiptLine.model_validate(receipt) for receipt in receipts],
    )


@router.post("/orders/{order_id}/refunds", status_code=status.HTTP_202_ACCEPTED)
async def refund(
    order_id: UUID,
    body: NewRefund,
    principal: Refunder,
    container: Wired,
    idempotency_key: Annotated[UUID, Header(description="A new UUID for every new refund")],
) -> RefundLine:
    """Take tickets back. They are void and their places on sale again at once; the money is sent
    in the background."""
    made = await container.refunds.request(
        principal, order_id, wanted=body.places, idempotency_key=idempotency_key
    )
    return RefundLine.model_validate(made)


@router.post("/refunds/{refund_id}/retry", status_code=status.HTTP_202_ACCEPTED)
async def retry_refund(refund_id: UUID, principal: Refunder, container: Wired) -> None:
    """After a refund was refused and the cause is dealt with."""
    await container.refunds.try_again(principal, refund_id)


@router.post("/orders/{order_id}/letters", status_code=status.HTTP_202_ACCEPTED)
async def send_tickets_again(order_id: UUID, principal: OrderReader, container: Wired) -> None:
    await container.orders.send_tickets_again(principal, order_id)


@router.get("/events/{event_id}/report")
async def report(event_id: UUID, principal: ReportReader, container: Wired) -> ReportAnswer:
    return ReportAnswer.model_validate(await container.reports.of_event(principal, event_id))
