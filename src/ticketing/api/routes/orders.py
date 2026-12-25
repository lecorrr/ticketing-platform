"""A buyer's order. There are no buyer accounts: whoever holds the order's token owns it."""

from datetime import datetime
from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, Header, status
from pydantic import Field

from ticketing.api.deps import Address, OrderOwner, Wired
from ticketing.api.gate import Gated
from ticketing.api.schemas import Answer, Body, Email, Name
from ticketing.core.orders import OrderStatus
from ticketing.services.orders import OrderRequest, OrderView
from ticketing.store import limits

router = APIRouter(prefix="/v1", tags=["orders"], route_class=Gated)

Owned = Annotated[UUID, Depends(OrderOwner())]


class NewOrder(Body):
    # Either numbers from the seat map, or a zone and how many places side by side.
    places: list[Annotated[int, Field(ge=1, le=100_000)]] = Field(default=[], max_length=20)
    zone_id: UUID | None = None
    quantity: Annotated[int, Field(ge=0, le=20)] = 0
    email: Email
    name: Name
    language: Literal["uk", "en"] = "uk"


class OrderCreated(Answer):
    id: UUID
    number: str
    # Shown once here and in the letter's link. It goes into the X-Order-Token header.
    token: str
    total_kop: int
    hold_expires_at: datetime | None


class LineAnswer(Answer):
    place: int
    zone: str
    section: str
    row: str | None
    seat: str | None
    price_kop: int
    fee_kop: int
    ticket_status: str | None


class OrderEvent(Answer):
    id: UUID
    title: str
    starts_at: datetime
    hall: str
    city: str
    address: str
    status: str


class PaymentState(Answer):
    provider: str
    status: str


class OrderAnswer(Answer):
    id: UUID
    number: str
    status: OrderStatus
    email: str
    name: str
    language: str
    tickets_kop: int
    fee_kop: int
    total_kop: int
    hold_expires_at: datetime | None
    paid_at: datetime | None
    event: OrderEvent
    lines: list[LineAnswer]
    payment: PaymentState | None


def order_answer(view: OrderView) -> OrderAnswer:
    order = view.order
    return OrderAnswer(
        id=order.id,
        number=order.number,
        status=OrderStatus(order.status),
        email=order.email,
        name=order.buyer_name,
        language=order.language,
        tickets_kop=order.tickets_kop,
        fee_kop=order.fee_kop,
        total_kop=order.total_kop,
        hold_expires_at=order.hold_expires_at,
        paid_at=order.paid_at,
        event=OrderEvent(
            id=view.event.id,
            title=view.event.title,
            starts_at=view.event.starts_at,
            hall=view.hall,
            city=view.city,
            address=view.address,
            status=view.event.status,
        ),
        lines=[LineAnswer.model_validate(line) for line in view.lines],
        # The last attempt, so that the page can say "declined" and offer another.
        payment=PaymentState.model_validate(view.payments[-1]) if view.payments else None,
    )


@router.post("/events/{event_id}/orders", status_code=status.HTTP_201_CREATED)
async def make_order(
    event_id: UUID,
    body: NewOrder,
    container: Wired,
    address: Address,
    idempotency_key: Annotated[UUID, Header(description="A new UUID for every new order")],
    x_pass: Annotated[str | None, Header(max_length=1000)] = None,
) -> OrderCreated:
    """Hold places. Sent again with the same key, it answers with the same order."""
    await container.limiter.take(limits.MAKE_ORDER, address)
    order = await container.orders.make(
        OrderRequest(
            event_id=event_id,
            email=body.email,
            buyer_name=body.name,
            language=body.language,
            idempotency_key=idempotency_key,
            places=tuple(body.places),
            zone_id=body.zone_id,
            quantity=body.quantity,
        ),
        x_pass,
    )
    return OrderCreated(
        id=order.id,
        number=order.number,
        token=container.order_tokens.issue(order.id),
        total_kop=order.total_kop,
        hold_expires_at=order.hold_expires_at,
    )


@router.get("/orders/{order_id}")
async def show_order(order_id: Owned, container: Wired) -> OrderAnswer:
    return order_answer(await container.orders.view(order_id))


@router.delete("/orders/{order_id}", status_code=status.HTTP_204_NO_CONTENT)
async def cancel_order(order_id: Owned, container: Wired) -> None:
    """Let the places go before paying. A paid order is refunded by the organiser."""
    await container.orders.cancel(order_id)
