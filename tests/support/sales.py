"""Buying tickets from start to finish."""

from dataclasses import dataclass
from typing import Any
from uuid import UUID, uuid4

import httpx

from tests.support.shows import Show, order
from tests.support.simulators import Providers
from ticketing.container import Container
from ticketing.core.payments import Provider


@dataclass
class Shop:
    api: httpx.AsyncClient
    worker: Container
    providers: Providers

    async def hold(self, show: Show, places: list[int], **more: Any) -> "Purchase":
        made = await order(self.api, show, places=places, **more)
        assert made.status_code == 201, made.text
        return Purchase(self, show, UUID(made.json()["id"]), made.json()["token"])

    async def buy(
        self, show: Show, places: list[int], *, provider: str = "monobank", **more: Any
    ) -> "Purchase":
        """Held, paid, and everything the callback leads to done."""
        purchase = await self.hold(show, places, **more)
        await purchase.pay(provider)
        assert (await purchase.see())["status"] == "paid"
        return purchase

    async def buy_quietly(self, show: Show, places: list[int]) -> str:
        """Bought although the callback got lost. Returns monobank's number of the payment."""
        purchase = await self.hold(show, places)
        await purchase.pay("monobank")
        payment = (await purchase.own())["payments"][0]
        report = await self.worker.providers[Provider.MONOBANK].report(
            UUID(payment["id"]), payment["provider_ref"]
        )
        assert report is not None
        await self.worker.settlement.apply(report)
        return report.provider_ref


@dataclass
class Purchase:
    shop: Shop
    show: Show
    id: UUID
    token: str

    @property
    def headers(self) -> dict[str, str]:
        return {"x-order-token": self.token}

    async def see(self) -> dict[str, Any]:
        answer = await self.shop.api.get(f"/v1/orders/{self.id}", headers=self.headers)
        assert answer.status_code == 200, answer.text
        seen: dict[str, Any] = answer.json()
        return seen

    async def form(self, provider: str) -> dict[str, Any]:
        answer = await self.shop.api.post(
            f"/v1/orders/{self.id}/payments", json={"provider": provider}, headers=self.headers
        )
        assert answer.status_code == 201, answer.text
        form: dict[str, Any] = answer.json()
        return form

    async def pay(self, provider: str, outcome: str = "success") -> dict[str, Any]:
        form = await self.form(provider)
        await self.shop.providers.pay(form, outcome)
        await self.shop.worker.payments.handle_callbacks()
        return form

    async def refund(
        self, places: list[int] | None = None, key: UUID | None = None
    ) -> httpx.Response:
        return await self.show.organiser.owner.post(
            f"/v1/organiser/orders/{self.id}/refunds",
            {"places": places},
            headers={"idempotency-key": str(key or uuid4())},
        )

    async def own(self) -> dict[str, Any]:
        """The order as the organiser sees it, with payments, refunds and receipts."""
        answer = await self.show.organiser.owner.get(f"/v1/organiser/orders/{self.id}")
        assert answer.status_code == 200, answer.text
        seen: dict[str, Any] = answer.json()
        return seen
