"""An organiser's own side: orders, refunds and figures."""

from datetime import datetime
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Header, status
from pydantic import Field

from ticketing.api.deps import Allowed, Wired
from ticketing.api.gate import Gated
from ticketing.api.routes.orders import OrderAnswer, order_answer
from ticketing.api.schemas import Answer, Body
from ticketing.core.access import Permission, Principal

router = APIRouter(prefix="/v1/organiser", tags=["sales"], route_class=Gated)

OrderReader = Annotated[Principal, Depends(Allowed(Permission.ORDERS_READ))]
Refunder = Annotated[Principal, Depends(Allowed(Permission.ORDERS_REFUND))]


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


class NewRefund(Body):
    # Left out, all tickets of the order that are still valid.
    places: Annotated[list[int], Field(min_length=1, max_length=20)] | None = None


@router.get("/orders/{order_id}")
async def own_order(order_id: UUID, principal: OrderReader, container: Wired) -> OwnOrder:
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
