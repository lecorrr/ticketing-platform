"""Whatever a provider, a network or a buyer does, the buyer ends up with the tickets or with the
money. After every test here the books are checked against every rule in db/reports.py."""

from collections.abc import AsyncIterator

import asyncpg
import httpx
import pytest

from tests.support.clock import Clock
from tests.support.people import Organiser
from tests.support.sales import Purchase, Shop
from tests.support.shows import put_on
from ticketing.container import Container
from ticketing.core.payments import Provider

BOTH = pytest.mark.parametrize("provider", ["liqpay", "monobank"])


@pytest.fixture(autouse=True)
async def _everything_adds_up(worker: Container) -> AsyncIterator[None]:
    yield
    _, broken = await worker.reports.verify()
    assert not broken


async def ledger(superuser: asyncpg.Connection, purchase: Purchase) -> dict[str, int]:
    rows = await superuser.fetch(
        """SELECT e.account, sum(e.amount_kop)::bigint AS total FROM ledger_entries e
           JOIN ledger_transactions t ON t.id = e.transaction_id
           JOIN payments p ON p.id = t.payment_id WHERE p.order_id = $1 GROUP BY e.account""",
        purchase.id,
    )
    return {row["account"]: row["total"] for row in rows if row["total"]}


@BOTH
async def test_paying_turns_places_into_tickets(
    organiser: Organiser, shop: Shop, superuser: asyncpg.Connection, provider: str
) -> None:
    show = await put_on(organiser)
    purchase = await shop.hold(show, [1, 2])
    await purchase.form(provider)
    assert (await purchase.see())["status"] == "awaiting_payment"
    await purchase.pay(provider)
    seen = await purchase.see()
    assert seen["status"] == "paid"
    assert [line["ticket_status"] for line in seen["lines"]] == ["valid", "valid"]
    assert await ledger(superuser, purchase) == {
        f"provider:{provider}": 105000,
        "organiser": -100000,
        "fees": -5000,
    }
    waiting = await superuser.fetch("SELECT kind FROM letters WHERE about_id = $1", purchase.id)
    assert [row["kind"] for row in waiting] == ["tickets"]


async def test_a_declined_card_can_be_followed_by_a_good_one(
    organiser: Organiser, shop: Shop
) -> None:
    purchase = await shop.hold(await put_on(organiser), [1])
    await purchase.pay("monobank", "failure")
    seen = await purchase.see()
    assert (seen["status"], seen["payment"]["status"]) == ("awaiting_payment", "failed")
    await purchase.pay("liqpay")
    assert (await purchase.see())["status"] == "paid"


async def test_when_one_provider_is_down_the_other_one_works(
    organiser: Organiser, shop: Shop, web: Container
) -> None:
    purchase = await shop.hold(await put_on(organiser), [1])
    shop.providers.faults(down=["monobank"])
    refused = await shop.api.post(
        f"/v1/orders/{purchase.id}/payments",
        json={"provider": "monobank"},
        headers=purchase.headers,
    )
    assert (refused.status_code, refused.json()["code"]) == (503, "provider_unavailable")
    await purchase.pay("liqpay")
    assert (await purchase.see())["status"] == "paid"
    shop.providers.faults(down=[])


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


async def test_what_cannot_be_paid(
    organiser: Organiser, shop: Shop, clock: Clock, api: httpx.AsyncClient
) -> None:
    show = await put_on(organiser)
    paid = await shop.buy(show, [1])
    late = await shop.hold(show, [2])
    clock.forward(minutes=11)
    for purchase, problem in ((paid, "nothing to pay"), (late, "time to pay is over")):
        answer = await api.post(
            f"/v1/orders/{purchase.id}/payments",
            json={"provider": "liqpay"},
            headers=purchase.headers,
        )
        assert answer.status_code == 409
        assert problem in answer.json()["detail"]
