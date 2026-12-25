"""Whatever a provider, a network or a buyer does, the buyer ends up with the tickets or with the
money. After every test here the books are checked against every rule in db/reports.py."""

import asyncio
import json
from collections.abc import AsyncIterator
from uuid import UUID, uuid4

import asyncpg
import httpx
import pytest

from tests.support.clock import Clock
from tests.support.people import Organiser
from tests.support.sales import Purchase, Shop
from tests.support.shows import SEATS, put_on
from tests.support.simulators import Providers
from ticketing.container import Container
from ticketing.core.payments import PaymentReport, Provider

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


async def test_the_pay_button_pressed_twice_opens_the_same_payment(
    organiser: Organiser, shop: Shop
) -> None:
    purchase = await shop.hold(await put_on(organiser), [1])
    first, second = await asyncio.gather(purchase.form("monobank"), purchase.form("monobank"))
    third = await purchase.form("monobank")
    assert first["url"] == second["url"] == third["url"]
    assert len((await purchase.own())["payments"]) == 1


@BOTH
async def test_callbacks_that_come_twice_or_out_of_order_change_nothing(
    organiser: Organiser, shop: Shop, superuser: asyncpg.Connection, provider: str
) -> None:
    shop.providers.faults(repeated_callbacks=1)
    purchase = await shop.buy(await put_on(organiser), [1, 2], provider=provider)
    # Everything that ever arrived, once more and the latest first.
    await superuser.execute("UPDATE provider_events SET handled_at = NULL")
    bodies = await superuser.fetch("SELECT provider, body FROM provider_events ORDER BY id DESC")
    for row in bodies:
        known = shop.worker.providers[row["provider"]]
        await shop.worker.settlement.apply(known.read(row["body"]))
    await shop.worker.payments.handle_callbacks()
    tickets = await superuser.fetchval(
        "SELECT count(*) FROM tickets WHERE order_id = $1", purchase.id
    )
    assert tickets == 2


async def test_a_declined_card_can_be_followed_by_a_good_one(
    organiser: Organiser, shop: Shop
) -> None:
    purchase = await shop.hold(await put_on(organiser), [1])
    await purchase.pay("monobank", "failure")
    seen = await purchase.see()
    assert (seen["status"], seen["payment"]["status"]) == ("awaiting_payment", "failed")
    await purchase.pay("liqpay")
    assert (await purchase.see())["status"] == "paid"


async def test_two_workers_never_work_on_the_same_callback(
    organiser: Organiser, shop: Shop, superuser: asyncpg.Connection
) -> None:
    show = await put_on(organiser)
    purchases = [await shop.hold(show, [seat]) for seat in SEATS[:8]]
    for purchase in purchases:
        await shop.providers.pay(await purchase.form("monobank"))
    waiting = "SELECT count(*) FROM provider_events WHERE handled_at IS NULL"
    came = await superuser.fetchval(waiting)
    assert came >= len(purchases)
    handled = await asyncio.gather(*(shop.worker.payments.handle_callbacks() for _ in range(4)))
    assert sum(handled) == came
    assert await superuser.fetchval(waiting) == 0
    assert {(await purchase.see())["status"] for purchase in purchases} == {"paid"}


@pytest.mark.parametrize(
    ("provider", "body", "headers"),
    [
        ("liqpay", b"data=e30=&signature=bm90aGluZw==", {}),
        ("liqpay", b"", {}),
        ("monobank", b'{"status":"success"}', {"x-sign": "bm90aGluZw=="}),
        ("monobank", b'{"status":"success"}', {}),
        ("monobank", b'{"status":"success"}', {"x-sign": "%%%"}),
    ],
)
async def test_a_forged_callback_is_refused_and_not_kept(
    api: httpx.AsyncClient,
    superuser: asyncpg.Connection,
    providers: Providers,
    provider: str,
    body: bytes,
    headers: dict[str, str],
) -> None:
    before = await superuser.fetchval("SELECT count(*) FROM provider_events")
    answer = await api.post(f"/v1/callbacks/{provider}", content=body, headers=headers)
    assert (answer.status_code, answer.json()["code"]) == (401, "unauthenticated")
    assert await superuser.fetchval("SELECT count(*) FROM provider_events") == before


async def test_a_callback_nobody_understands_does_not_stop_the_others(
    organiser: Organiser, shop: Shop, superuser: asyncpg.Connection
) -> None:
    await superuser.execute(
        "INSERT INTO provider_events (provider, body, body_hash) VALUES ('monobank', $1, $2)",
        '{"invoiceId": "x", "status": "success", "ccy": 980, "reference": "not one of ours"}',
        uuid4().bytes,
    )
    await shop.buy(await put_on(organiser), [1])
    left = await superuser.fetchval("SELECT count(*) FROM provider_events WHERE handled_at IS NULL")
    assert left == 0


async def test_a_new_key_of_monobank_is_noticed(
    organiser: Organiser, shop: Shop, web: Container, providers: Providers
) -> None:
    show = await put_on(organiser)
    await shop.buy(show, [1])
    await providers.browser.post("/sim/monobank/new-key")
    purchase = await shop.hold(show, [2])
    await purchase.pay("monobank")
    assert (await purchase.see())["status"] == "awaiting_payment", "the key was asked for just now"
    monobank = web.providers["monobank"]  # type: ignore[index]
    monobank._key_read_at -= 601  # type: ignore[attr-defined]
    await purchase.pay("liqpay")
    other = await shop.buy(show, [3])
    assert (await other.see())["status"] == "paid"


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


async def test_money_that_went_back_before_we_heard_of_it_buys_nothing(
    organiser: Organiser, shop: Shop
) -> None:
    """Both callbacks got lost, and somebody returned the money in the provider's cabinet."""
    shop.providers.faults(lost_callbacks=1)
    purchase = await shop.hold(await put_on(organiser), [1])
    await purchase.pay("monobank")
    payment = (await purchase.own())["payments"][0]
    bank = shop.providers.simulators.bank
    assert bank.give_back(bank.payments["monobank", payment["provider_ref"]], 52500, None)
    await shop.worker.payments.check(organiser.id, payment["id"])
    seen = await purchase.see()
    assert (seen["status"], seen["payment"]["status"]) == ("awaiting_payment", "failed")


async def test_a_callback_that_could_not_be_handled_is_tried_again(
    organiser: Organiser, shop: Shop, monkeypatch: pytest.MonkeyPatch
) -> None:
    show = await put_on(organiser)
    unlucky, other = await shop.hold(show, [1]), await shop.hold(show, [2])
    apply = shop.worker.settlement.apply

    async def fail_for_one(report: PaymentReport) -> bool:
        if report.payment_id == UUID((await unlucky.own())["payments"][0]["id"]):
            raise RuntimeError("the test wants it to fail")
        return await apply(report)

    with monkeypatch.context() as patch:
        patch.setattr(shop.worker.settlement, "apply", fail_for_one)
        await unlucky.pay("monobank")
        await other.pay("monobank")
    assert (await other.see())["status"] == "paid", "one bad callback held up the next"
    assert (await unlucky.see())["status"] == "awaiting_payment"
    await shop.worker.payments.handle_callbacks()
    assert (await unlucky.see())["status"] == "paid"


async def test_a_signed_callback_about_nothing_of_ours_is_put_aside(
    shop: Shop, superuser: asyncpg.Connection
) -> None:
    stranger = json.dumps(
        {
            "invoiceId": uuid4().hex,
            "status": "success",
            "ccy": 980,
            "amount": 100,
            "reference": str(uuid4()),
        }
    )
    row = await superuser.fetchval(
        "INSERT INTO provider_events (provider, body, body_hash) VALUES ('monobank', $1, $2)"
        " RETURNING id",
        stranger,
        uuid4().bytes,
    )
    await shop.worker.payments.handle_callbacks()
    handled = await superuser.fetchval("SELECT handled_at FROM provider_events WHERE id = $1", row)
    assert handled is not None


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
