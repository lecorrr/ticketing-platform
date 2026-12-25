"""Paying for an order, and what the providers call back with."""

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Request, Response, status

from ticketing.api.deps import OrderOwner, Wired
from ticketing.api.gate import Gated
from ticketing.api.schemas import Answer, Body
from ticketing.core.payments import Provider
from ticketing.store import limits

router = APIRouter(prefix="/v1", tags=["payments"], route_class=Gated)
# Never turned away: they say that somebody has paid, and one of the providers asks three times
# at most.
callbacks = APIRouter(prefix="/v1/callbacks", tags=["payments"])

Owned = Annotated[UUID, Depends(OrderOwner())]


class StartPayment(Body):
    provider: Provider


class PayFormAnswer(Answer):
    """Where to send the buyer. For POST, the fields go into a form that submits itself."""

    method: str
    url: str
    fields: dict[str, str]


@router.get("/payment-methods")
async def payment_methods(container: Wired) -> list[Provider]:
    return container.payments.available


@router.post("/orders/{order_id}/payments", status_code=status.HTTP_201_CREATED)
async def start_payment(order_id: Owned, body: StartPayment, container: Wired) -> PayFormAnswer:
    """Start to pay, or go back to a payment that was started."""
    await container.limiter.take(limits.START_PAYMENT, str(order_id))
    organiser_id = await container.owners.of_order(order_id)
    form = await container.payments.start(organiser_id, order_id, body.provider)
    return PayFormAnswer.model_validate(form)


@router.post("/orders/{order_id}/payments/returned", status_code=status.HTTP_202_ACCEPTED)
async def returned(order_id: Owned, container: Wired) -> None:
    """The buyer is back from the provider's page and the order is still not paid a few seconds
    later. The provider is asked now, in case its callback got lost."""
    await container.limiter.take(limits.RETURNED, str(order_id))
    organiser_id = await container.owners.of_order(order_id)
    await container.payments.ask_soon(organiser_id, order_id)


@router.get("/orders/{order_id}/tickets.pdf", response_class=Response)
async def tickets(order_id: Owned, container: Wired) -> Response:
    await container.limiter.take(limits.DOWNLOAD_TICKETS, str(order_id))
    organiser_id = await container.owners.of_order(order_id)
    return Response(
        await container.papers.of_order(organiser_id, order_id),
        media_type="application/pdf",
        headers={"content-disposition": 'attachment; filename="tickets.pdf"'},
    )


@callbacks.post("/{provider}")
async def callback(provider: Provider, request: Request, container: Wired) -> dict[str, str]:
    """For the providers. Who sent it is proved by the signature over the body, so the body is
    taken as it came and not parsed before that is checked."""
    await container.payments.accept_callback(provider, await request.body(), request.headers)
    return {"status": "ok"}
