"""Whatever a provider, a network or a buyer does, the buyer ends up with the tickets or with the
money. After every test here the books are checked against every rule in db/reports.py."""

import pytest

from tests.support.people import Organiser
from tests.support.sales import Shop
from tests.support.shows import put_on
from ticketing.container import Container
from ticketing.core.payments import Provider


async def test_a_provider_that_is_not_set_up_is_not_offered(
    organiser: Organiser, shop: Shop, web: Container, monkeypatch: pytest.MonkeyPatch
) -> None:
    purchase = await shop.hold(await put_on(organiser), [1])
    only_liqpay = {Provider.LIQPAY: web.providers[Provider.LIQPAY]}
    monkeypatch.setattr(web.payments, "_providers", only_liqpay)
    assert (await shop.api.get("/v1/payment-methods")).json() == ["liqpay"]
    answer = await shop.api.post(
        f"/v1/orders/{purchase.id}/payments",
        json={"provider": "monobank"},
        headers=purchase.headers,
    )
    assert (answer.status_code, answer.json()["code"]) == (422, "invalid_request")
