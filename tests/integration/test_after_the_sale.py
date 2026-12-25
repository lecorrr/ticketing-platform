"""Fiscal receipts and letters."""

from collections.abc import AsyncIterator
from typing import Any
from uuid import UUID

import asyncpg
import httpx
import pytest

from tests.support.clock import Clock
from tests.support.papers import codes_in, text_of
from tests.support.people import PASSWORD, Organiser
from tests.support.post import PostBox
from tests.support.sales import Purchase, Shop
from tests.support.shows import put_on
from tests.support.smtp import SmtpServer
from ticketing.container import Container
from ticketing.core.access import Role
from ticketing.providers.mail import Mailer


@pytest.fixture
async def post_box() -> AsyncIterator[PostBox]:
    async with httpx.AsyncClient() as client:
        yield PostBox(client)


@pytest.fixture
async def strict_mail(
    worker: Container, monkeypatch: pytest.MonkeyPatch
) -> AsyncIterator[SmtpServer]:
    """The program sends its letters to this server for the time of the test."""
    async with SmtpServer() as server:
        mailer = Mailer(f"smtp://{server.address}", "tickets@example.com")
        monkeypatch.setattr(worker.letters, "_mailer", mailer)
        yield server


async def register(shop: Shop, purchase: Purchase) -> list[dict[str, Any]]:
    """Hands an order's receipts in, and then asks what became of them."""
    for _ in range(2):
        for receipt in (await purchase.own())["receipts"]:
            await shop.worker.fiscal.register(purchase.show.organiser.id, UUID(receipt["id"]))
    seen: list[dict[str, Any]] = (await purchase.own())["receipts"]
    return seen


def at_checkbox(shop: Shop, receipt: dict[str, Any]) -> dict[str, Any]:
    return shop.providers.simulators.checkbox.receipts[UUID(receipt["id"])]


async def test_a_sale_and_a_return_are_registered(organiser: Organiser, shop: Shop) -> None:
    purchase = await shop.buy(await put_on(organiser), [1, 2])
    [sale] = await register(shop, purchase)
    assert (sale["kind"], sale["status"]) == ("sale", "done")
    assert sale["fiscal_code"]
    known = at_checkbox(shop, sale)
    assert known["total_sum"] == 105000
    assert UUID(sale["id"]).version == 4, "Checkbox asks for a random UUID"
    await purchase.refund([2])
    refund = (await purchase.own())["refunds"][0]
    await shop.worker.refunds.send(organiser.id, UUID(refund["id"]))
    _, returned = await register(shop, purchase)
    assert (returned["kind"], returned["status"]) == ("return", "done")
    known = at_checkbox(shop, returned)
    assert (known["type"], known["total_sum"]) == ("RETURN", 52500)
    assert known["related_receipt_id"] == sale["id"]


async def test_a_receipt_whose_answer_is_lost_is_registered_once(
    organiser: Organiser, shop: Shop, clock: Clock
) -> None:
    purchase = await shop.buy(await put_on(organiser), [1])
    before = len(shop.providers.simulators.checkbox.receipts)
    shop.providers.faults(lost_answers=1)
    assert (await register(shop, purchase))[0]["status"] == "sent"
    shop.providers.faults(lost_answers=0)
    clock.forward(minutes=2)
    assert (await register(shop, purchase))[0]["status"] == "done"
    assert len(shop.providers.simulators.checkbox.receipts) == before + 1


async def test_a_receipt_costs_two_requests_and_nobody_waits_for_the_tax_service(
    organiser: Organiser, shop: Shop, clock: Clock, superuser: asyncpg.Connection
) -> None:
    """Checkbox takes only so many. After a rush every one more is another hour of waiting."""
    show = await put_on(organiser)
    await register(shop, await shop.buy(show, [1]))  # signs in and opens the shift
    checkbox = shop.providers.simulators.checkbox
    purchase = await shop.buy(show, [2])
    [receipt] = (await purchase.own())["receipts"]
    due = "SELECT next_attempt_at FROM fiscal_receipts WHERE id = $1"
    before = checkbox.asked
    await shop.worker.fiscal.register(organiser.id, UUID(receipt["id"]))
    assert checkbox.asked == before + 1
    assert (await purchase.own())["receipts"][0]["status"] == "sent"
    assert (await superuser.fetchval(due, UUID(receipt["id"])) - clock()).total_seconds() == 5
    clock.forward(seconds=5)
    await shop.worker.fiscal.register(organiser.id, UUID(receipt["id"]))
    assert checkbox.asked == before + 2
    assert (await purchase.own())["receipts"][0]["status"] == "done"


async def test_a_shift_that_somebody_else_closed_is_opened_again(
    organiser: Organiser, shop: Shop
) -> None:
    show = await put_on(organiser)
    await register(shop, await shop.buy(show, [1]))
    shop.providers.simulators.checkbox.shift = None
    [receipt] = await register(shop, await shop.buy(show, [2]))
    assert receipt["status"] == "done"


async def test_a_return_waits_for_the_receipt_it_names(
    organiser: Organiser, shop: Shop, clock: Clock, superuser: asyncpg.Connection
) -> None:
    purchase = await shop.buy(await put_on(organiser), [1])
    await purchase.refund()
    refund = (await purchase.own())["refunds"][0]
    await shop.worker.refunds.send(organiser.id, UUID(refund["id"]))
    back = await superuser.fetchval(
        "SELECT id FROM fiscal_receipts WHERE order_id = $1 AND kind = 'return'", purchase.id
    )
    await shop.worker.fiscal.register(organiser.id, back)
    states = {receipt["kind"]: receipt["status"] for receipt in (await purchase.own())["receipts"]}
    assert states == {"sale": "requested", "return": "requested"}
    clock.forward(minutes=3)
    await register(shop, purchase)
    states = {receipt["kind"]: receipt["status"] for receipt in await register(shop, purchase)}
    assert states == {"sale": "done", "return": "done"}


async def test_a_refused_receipt_goes_again_under_a_new_number(
    organiser: Organiser, shop: Shop
) -> None:
    purchase = await shop.buy(await put_on(organiser), [1])
    shop.providers.faults(tax_errors=1)
    [refused] = await register(shop, purchase)
    assert refused["status"] == "failed"
    assert "ФСКО" in refused["failure"]
    shop.providers.faults(tax_errors=0)
    assert await shop.worker.fiscal.retry_failed(organiser.id) == 1
    [done] = await register(shop, purchase)
    assert (done["status"], done["id"] == refused["id"]) == ("done", False)


async def test_a_shift_is_opened_when_needed_and_closed_at_night(
    organiser: Organiser, shop: Shop
) -> None:
    show = await put_on(organiser)
    await register(shop, await shop.buy(show, [1]))
    assert await shop.worker.fiscal.close_day()
    assert not await shop.worker.fiscal.close_day(), "it is closing already"
    assert shop.providers.simulators.checkbox.shift is None
    assert not await shop.worker.fiscal.close_day(), "there was no shift to close"
    # In the meantime the cashier was signed out as well.
    shop.providers.simulators.checkbox.sign_everybody_out()
    [next_day] = await register(shop, await shop.buy(show, [2]))
    assert next_day["status"] == "done"


async def test_a_receipt_that_comes_while_the_shift_is_closing_goes_into_the_next_one(
    organiser: Organiser, shop: Shop
) -> None:
    show = await put_on(organiser)
    checkbox = shop.providers.simulators.checkbox
    await register(shop, await shop.buy(show, [1]))
    first = checkbox.shift
    assert await shop.worker.fiscal.close_day()
    [receipt] = await register(shop, await shop.buy(show, [2]))
    assert receipt["status"] == "done"
    assert first
    assert checkbox.shift
    assert checkbox.shift["id"] != first["id"]


async def test_no_shift_lasts_a_day_even_if_nobody_closes_it_at_night(
    organiser: Organiser, shop: Shop, clock: Clock
) -> None:
    """The reminder to close it stands in line with the receipts, and after a rush that is long."""
    show = await put_on(organiser)
    checkbox = shop.providers.simulators.checkbox
    shifts = []
    for place, hours in ((1, 0), (2, 22), (3, 1)):
        clock.forward(hours=hours)
        [receipt] = await register(shop, await shop.buy(show, [place]))
        assert receipt["status"] == "done"
        assert checkbox.shift
        shifts.append(checkbox.shift["id"])
    assert shifts[0] == shifts[1] != shifts[2]


async def send_letters(
    shop: Shop, superuser: asyncpg.Connection, organiser: Organiser
) -> list[tuple[str, str]]:
    ids = await superuser.fetch(
        "SELECT id FROM letters WHERE organiser_id = $1 AND status = 'waiting'", organiser.id
    )
    for row in ids:
        await shop.worker.letters.send(organiser.id, row["id"])
    rows = await superuser.fetch(
        "SELECT kind, status FROM letters WHERE organiser_id = $1 ORDER BY id", organiser.id
    )
    return [(row["kind"], row["status"]) for row in rows]


async def test_the_tickets_arrive_and_open_the_door(
    organiser: Organiser, shop: Shop, superuser: asyncpg.Connection, post_box: PostBox
) -> None:
    show = await put_on(organiser)
    purchase = await shop.buy(show, [1, 2])
    assert await send_letters(shop, superuser, organiser) == [("tickets", "sent")]
    seen = await purchase.see()
    [letter] = await post_box.letters_to(seen["email"])
    assert "Океан Ельзи" in letter["Subject"]
    assert f"http://test/order.html#{purchase.id}.{purchase.token}" in letter["Text"]
    assert letter["From"]["Name"] == "Test Concerts"
    attached = await post_box.attachment(letter)
    codes = codes_in(attached)
    assert len(codes) == 2
    assert seen["number"] in text_of(attached)
    downloaded = await shop.api.get(
        f"/v1/orders/{purchase.id}/tickets.pdf", headers=purchase.headers
    )
    assert downloaded.headers["content-type"] == "application/pdf"
    assert codes_in(downloaded.content) == codes


async def test_a_letter_about_money_that_went_back(
    organiser: Organiser, shop: Shop, superuser: asyncpg.Connection, post_box: PostBox
) -> None:
    purchase = await shop.buy(await put_on(organiser), [1, 2])
    await purchase.refund([1])
    refund = (await purchase.own())["refunds"][0]
    await shop.worker.refunds.send(organiser.id, UUID(refund["id"]))
    sent = await send_letters(shop, superuser, organiser)
    assert sent == [("tickets", "sent"), ("refunded", "sent")]
    newest, *_ = await post_box.letters_to((await purchase.see())["email"])
    assert "525,00" in newest["Subject"].replace("\N{NO-BREAK SPACE}", " ")


async def test_letters_to_buyers_and_non_buyers_of_a_cancelled_event(
    organiser: Organiser, shop: Shop, superuser: asyncpg.Connection, post_box: PostBox
) -> None:
    show = await put_on(organiser)
    paid, unpaid = await shop.buy(show, [1]), await shop.hold(show, [2])
    await organiser.owner.post(f"/v1/organiser/events/{show.id}/cancel")
    await shop.worker.refunds.refund_event(organiser.id, show.id)
    await send_letters(shop, superuser, organiser)
    letters = [
        (await post_box.letters_to((await purchase.see())["email"]))[0]
        for purchase in (paid, unpaid)
    ]
    assert letters[0]["Subject"] == letters[1]["Subject"]
    assert letters[0]["Text"] != letters[1]["Text"], "one of them never paid anything"


async def test_an_invitation_sent_again_carries_a_new_link(
    organiser: Organiser, shop: Shop, superuser: asyncpg.Connection, post_box: PostBox
) -> None:
    body = {"email": f"new-{organiser.id.hex[:8]}@example.com", "name": "Нова людина"}
    members = "/v1/staff/members"
    invited = await organiser.owner.post(members, body | {"role": Role.DOOR})
    await send_letters(shop, superuser, organiser)
    again = await organiser.owner.post(f"{members}/{invited.json()['id']}/invitation")
    assert again.status_code == 204, again.text
    await send_letters(shop, superuser, organiser)
    tokens = [
        letter["Text"].partition("http://test/invitation.html#")[2].split()[0]
        for letter in await post_box.letters_to(body["email"])
    ]
    accept = "/v1/staff/invitations/accept"
    answers = [
        await shop.api.post(accept, json={"invitation": token, "password": PASSWORD})
        for token in reversed(tokens)
    ]
    assert [answer.status_code for answer in answers] == [401, 204], "the old link still works"


def letter_seconds(shop: Shop) -> float:
    """How long letters with tickets have been waited for, all together."""
    read = shop.worker.metrics.registry.get_sample_value
    return read("ticketing_letter_seconds_sum", {"kind": "tickets"}) or 0


async def test_a_letter_waits_for_the_mail_server(
    organiser: Organiser,
    shop: Shop,
    superuser: asyncpg.Connection,
    strict_mail: SmtpServer,
    clock: Clock,
) -> None:
    await shop.buy(await put_on(organiser), [1])
    strict_mail.to_recipients = "451 come back later"
    assert await send_letters(shop, superuser, organiser) == [("tickets", "waiting")]
    strict_mail.to_recipients = "250 fine"
    assert await send_letters(shop, superuser, organiser) == [("tickets", "waiting")], "too soon"
    clock.forward(minutes=2)
    waited_s = letter_seconds(shop)
    assert await send_letters(shop, superuser, organiser) == [("tickets", "sent")]
    assert strict_mail.letters == 1
    assert letter_seconds(shop) - waited_s == pytest.approx(120, abs=5)


async def test_an_address_that_does_not_exist_is_given_up(
    organiser: Organiser, shop: Shop, superuser: asyncpg.Connection, strict_mail: SmtpServer
) -> None:
    purchase = await shop.buy(await put_on(organiser), [1])
    strict_mail.to_recipients = "550 nobody here has this name"
    assert await send_letters(shop, superuser, organiser) == [("tickets", "failed")]
    strict_mail.to_recipients = "250 fine"
    # The buyer rang up, and somebody pressed "send again".
    path = f"/v1/organiser/orders/{purchase.id}/letters"
    assert (await organiser.owner.post(path)).status_code == 202
    assert await send_letters(shop, superuser, organiser) == [("tickets", "sent")]


async def test_a_letter_wanted_again_while_it_is_being_sent(
    organiser: Organiser,
    shop: Shop,
    superuser: asyncpg.Connection,
    worker: Container,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The first sending must not tick off the second one."""
    await shop.buy(await put_on(organiser), [1])
    send = worker.mailer.send

    async def slow_server(*args: Any, **options: Any) -> None:
        await send(*args, **options)
        await superuser.execute(
            "UPDATE letters SET attempts = 0, next_attempt_at = now() WHERE organiser_id = $1",
            organiser.id,
        )

    monkeypatch.setattr(worker.mailer, "send", slow_server)
    assert await send_letters(shop, superuser, organiser) == [("tickets", "waiting")]
