"""Buying tickets from start to finish."""

from dataclasses import dataclass
from typing import Any
from uuid import UUID

import httpx

from tests.support.shows import Show, order
from tests.support.simulators import Providers
from ticketing.container import Container


@dataclass
class Shop:
    api: httpx.AsyncClient
    worker: Container
    providers: Providers

    async def hold(self, show: Show, places: list[int], **more: Any) -> "Purchase":
        made = await order(self.api, show, places=places, **more)
        assert made.status_code == 201, made.text
        return Purchase(self, show, UUID(made.json()["id"]), made.json()["token"])


@dataclass
class Purchase:
    shop: Shop
    show: Show
    id: UUID
    token: str

    @property
    def headers(self) -> dict[str, str]:
        return {"x-order-token": self.token}
