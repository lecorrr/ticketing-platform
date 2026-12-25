import asyncio
from collections.abc import AsyncIterator
from datetime import timedelta
from uuid import UUID, uuid4

import asyncpg
import pytest
from sqlalchemy import text

from tests.support.clock import Clock
from tests.support.people import Organiser
from tests.support.sales import Purchase, Shop
from tests.support.shows import order, put_on
from tests.support.simulators import Providers
from ticketing.container import Container
from ticketing.core.access import Role
from ticketing.db import orders, payments
from ticketing.services.reconcile import Kind

BOTH = pytest.mark.parametrize("provider", ["liqpay", "monobank"])
_SOMEBODY_WAITS = text("""
    SELECT count(*) FROM pg_stat_activity
    WHERE datname = current_database() AND wait_event_type = 'Lock'
""")


@pytest.fixture(autouse=True)
async def _everything_adds_up(worker: Container) -> AsyncIterator[None]:
    yield
    _, broken = await worker.reports.verify()
    assert not broken


async def send(shop: Shop, organiser: Organiser, purchase: Purchase) -> None:
    for refund in (await purchase.own())["refunds"]:
        await shop.worker.refunds.send(organiser.id, UUID(refund["id"]))


def given_back(providers: Providers, purchase: Purchase, payment: dict[str, object]) -> int:
    """By the provider's own books."""
    found = providers.simulators.bank.by_reference(str(payment["provider"]), str(payment["id"]))
    assert found is not None
    return found.refunded_kop


@BOTH
async def test_one_ticket_goes_back_and_its_place_is_on_sale_again(
    organiser: Organiser, shop: Shop, provider: str
) -> None:
    show = await put_on(organiser)
    purchase = await shop.buy(show, [1, 2], provider=provider)
    answer = await purchase.refund([2])
    assert answer.status_code == 202, answer.text
    assert (answer.json()["tickets_kop"], answer.json()["fee_kop"]) == (50000, 2500)
    seen = await purchase.see()
    assert seen["status"] == "paid"
    assert [line["ticket_status"] for line in seen["lines"]] == ["valid", "void"]
    assert (await order(shop.api, show, places=[2])).status_code == 201, "place 2 is still taken"
    await send(shop, organiser, purchase)
    own = await purchase.own()
    assert own["refunds"][0]["status"] == "succeeded"
    assert given_back(shop.providers, purchase, own["payments"][0]) == 52500


async def test_the_whole_order_goes_back(organiser: Organiser, shop: Shop) -> None:
    purchase = await shop.buy(await put_on(organiser), [1, 2])
    assert (await purchase.refund()).status_code == 202
    assert (await purchase.see())["status"] == "refunded"
    again = await purchase.refund()
    assert (again.status_code, again.json()["code"]) == (409, "conflict")


async def test_a_refund_asked_for_twice_is_made_once(organiser: Organiser, shop: Shop) -> None:
    purchase = await shop.buy(await put_on(organiser), [1, 2])
    key = uuid4()
    answers = await asyncio.gather(*(purchase.refund([1], key) for _ in range(5)))
    assert {answer.status_code for answer in answers} == {202}
    assert len({answer.json()["id"] for answer in answers}) == 1
    other = await purchase.refund([2], key)
    assert (other.status_code, other.json()["code"]) == (422, "invalid_request")


async def test_two_people_refund_the_same_ticket_at_once(organiser: Organiser, shop: Shop) -> None:
    purchase = await shop.buy(await put_on(organiser), [1, 2])
    answers = await asyncio.gather(*(purchase.refund([1]) for _ in range(5)))
    assert sorted(answer.status_code for answer in answers) == [202, 409, 409, 409, 409]


@BOTH
async def test_a_refund_whose_answer_is_lost_is_not_sent_twice(
    organiser: Organiser, shop: Shop, clock: Clock, provider: str
) -> None:
    """The provider has given the money back and the program does not know. Sending the request
    again would give it back a second time."""
    purchase = await shop.buy(await put_on(organiser), [1, 2], provider=provider)
    await purchase.refund([1])
    shop.providers.faults(lost_answers=1)
    await send(shop, organiser, purchase)
    assert (await purchase.own())["refunds"][0]["status"] == "sent"
    shop.providers.faults(lost_answers=0)
    clock.forward(minutes=2)
    await send(shop, organiser, purchase)
    own = await purchase.own()
    assert own["refunds"][0]["status"] == "succeeded"
    assert given_back(shop.providers, purchase, own["payments"][0]) == 52500


async def test_a_refund_that_never_arrived_is_sent_again(
    organiser: Organiser, shop: Shop, clock: Clock
) -> None:
    purchase = await shop.buy(await put_on(organiser), [1])
    await purchase.refund()
    shop.providers.faults(down=["monobank"])
    await send(shop, organiser, purchase)
    assert (await purchase.own())["refunds"][0]["status"] == "sent"
    shop.providers.faults(down=[])
    clock.forward(minutes=2)
    await send(shop, organiser, purchase)
    own = await purchase.own()
    assert own["refunds"][0]["status"] == "succeeded"
    assert given_back(shop.providers, purchase, own["payments"][0]) == 52500


async def test_a_refund_ends_while_a_callback_for_the_same_payment_is_worked_on(
    organiser: Organiser, shop: Shop
) -> None:
    """Both lock the order and the payment. If not in the same order, each waits for the other."""
    purchase = await shop.buy(await put_on(organiser), [1, 2])
    await purchase.refund()
    payment_id = UUID((await purchase.own())["payments"][0]["id"])
    async with shop.worker.database.as_organiser(organiser.id) as callback:
        await orders.find(callback, purchase.id, lock=True)
        sending = asyncio.create_task(send(shop, organiser, purchase))
        while not await callback.scalar(_SOMEBODY_WAITS):  # noqa: ASYNC110 - it tells nobody
            await asyncio.sleep(0.01)
        await payments.find(callback, payment_id, lock=True)
    await sending
    assert (await purchase.own())["refunds"][0]["status"] == "succeeded"


@BOTH
async def test_a_refund_that_takes_its_time(
    organiser: Organiser, shop: Shop, clock: Clock, provider: str
) -> None:
    shop.providers.faults(slow_refunds=1)
    purchase = await shop.buy(await put_on(organiser), [1], provider=provider)
    await purchase.refund()
    await send(shop, organiser, purchase)
    assert (await purchase.own())["refunds"][0]["status"] == "sent"
    clock.forward(minutes=2)
    await send(shop, organiser, purchase)
    own = await purchase.own()
    assert own["refunds"][0]["status"] == "succeeded"
    assert given_back(shop.providers, purchase, own["payments"][0]) == 52500


@BOTH
async def test_two_refunds_of_one_payment_go_one_after_the_other(
    organiser: Organiser, shop: Shop, clock: Clock, provider: str
) -> None:
    purchase = await shop.buy(await put_on(organiser), [1, 2], provider=provider)
    shop.providers.faults(slow_refunds=1)
    await purchase.refund([1])
    await send(shop, organiser, purchase)
    await purchase.refund([2])
    await send(shop, organiser, purchase)
    assert [r["status"] for r in (await purchase.own())["refunds"]] == ["sent", "requested"]
    for _ in range(3):
        clock.forward(minutes=5)
        await send(shop, organiser, purchase)
    own = await purchase.own()
    assert [refund["status"] for refund in own["refunds"]] == ["succeeded", "succeeded"]
    assert given_back(shop.providers, purchase, own["payments"][0]) == 105000


async def test_a_refused_refund_waits_for_a_person(
    organiser: Organiser, shop: Shop, clock: Clock
) -> None:
    purchase = await shop.buy(await put_on(organiser), [1])
    payment = (await purchase.own())["payments"][0]
    bank = shop.providers.simulators.bank
    account = bank.by_reference("monobank", payment["id"])
    assert account is not None
    account.status = "failure"  # so there is nothing to take the money from
    await purchase.refund()
    await send(shop, organiser, purchase)
    refund = (await purchase.own())["refunds"][0]
    assert refund["status"] == "failed"
    assert "BAD_REQUEST" in refund["failure"]
    account.status = "success"
    path = f"/v1/organiser/refunds/{refund['id']}/retry"
    assert (await organiser.owner.post(path)).status_code == 202
    await send(shop, organiser, purchase)
    assert (await purchase.own())["refunds"][0]["status"] == "succeeded"
    assert (await organiser.owner.post(path)).status_code == 409


async def test_only_those_who_may_refund_do(organiser: Organiser, shop: Shop) -> None:
    purchase = await shop.buy(await put_on(organiser), [1])
    path = f"/v1/organiser/orders/{purchase.id}/refunds"
    key = {"idempotency-key": str(uuid4())}
    for role in (Role.MANAGER, Role.DOOR):
        person = await organiser.member(role)
        assert (await person.post(path, {}, headers=key)).status_code == 403
    stale = await organiser.member(Role.FINANCE, fresh=False)
    answer = await stale.post(path, {}, headers=key)
    assert (answer.status_code, answer.json()["code"]) == (403, "second_factor_needed")
    finance = await organiser.member(Role.FINANCE)
    assert (await finance.post(path, {}, headers=key)).status_code == 202


async def test_a_cancelled_event_gives_everybody_everything_back(
    organiser: Organiser, shop: Shop, superuser: asyncpg.Connection
) -> None:
    show = await put_on(organiser)
    paid = [await shop.buy(show, [1, 2]), await shop.buy(show, [3], provider="liqpay")]
    paying = await shop.hold(show, [4])
    form = await paying.form("monobank")
    choosing = await shop.hold(show, [5])
    cancelled = await organiser.owner.post(f"/v1/organiser/events/{show.id}/cancel")
    assert cancelled.status_code == 202
    assert await shop.worker.refunds.refund_event(organiser.id, show.id) == 4
    assert await shop.worker.refunds.refund_event(organiser.id, show.id) == 0, "it did it again"
    for purchase in paid:
        await send(shop, organiser, purchase)
        assert (await purchase.see())["status"] == "refunded"
    # Somebody was typing in a card number all that time.
    await shop.providers.pay(form)
    await shop.worker.payments.handle_callbacks()
    await send(shop, organiser, paying)
    assert (await paying.own())["refunds"][0]["reason"] == "event_cancelled"
    assert (await choosing.see())["status"] == "cancelled"
    left = await superuser.fetchval(
        """SELECT coalesce(sum(abs(total)), 0) FROM (
               SELECT sum(e.amount_kop) AS total FROM ledger_entries e
               JOIN ledger_transactions t ON t.id = e.transaction_id
               WHERE t.event_id = $1 GROUP BY e.account) AS accounts""",
        show.id,
    )
    assert left == 0, "somebody still has money of a cancelled event"


async def test_the_nightly_comparison_finds_what_everything_else_missed(
    organiser: Organiser, shop: Shop, clock: Clock, superuser: asyncpg.Connection
) -> None:
    show = await put_on(organiser)
    good = await shop.buy(show, [1])
    by_hand = await shop.buy(show, [2], provider="liqpay")
    payment = (await by_hand.own())["payments"][0]
    account = shop.providers.simulators.bank.by_reference("liqpay", payment["id"])
    assert account is not None
    shop.providers.simulators.bank.give_back(account, 1000, None)
    other_amount = await shop.buy(show, [5])
    ref = (await other_amount.own())["payments"][0]["provider_ref"]
    shop.providers.simulators.bank.payments["monobank", ref].amount_kop += 100
    missed = await shop.hold(show, [3])
    shop.providers.faults(lost_callbacks=1)
    await missed.pay("monobank")
    vanished = await shop.buy_quietly(show, [4])
    del shop.providers.simulators.bank.payments["monobank", vanished]
    clock.forward(minutes=1)
    found = await shop.worker.reconciliation.compare(clock() - timedelta(hours=3), clock())
    here = {
        difference.kind: difference
        for difference in found
        if difference.payment_id
        and await superuser.fetchval(
            "SELECT organiser_id FROM payments WHERE id = $1", difference.payment_id
        )
        == organiser.id
    }
    assert set(here) == {
        Kind.OTHER_REFUND,
        Kind.MISSED,
        Kind.UNKNOWN_THERE,
        Kind.OTHER_AMOUNT,
    }
    assert (here[Kind.OTHER_AMOUNT].ours_kop, here[Kind.OTHER_AMOUNT].theirs_kop) == (52500, 52600)
    assert here[Kind.OTHER_REFUND].theirs_kop == 1000
    assert here[Kind.UNKNOWN_THERE].provider_ref == vanished
    assert (await missed.see())["status"] == "paid", "it was found and not put right"
    assert (await good.see())["status"] == "paid"
