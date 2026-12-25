import asyncio
from collections import Counter
from datetime import timedelta
from typing import Any
from uuid import uuid4

import asyncpg
import httpx
import pytest

from tests.support.clock import Clock
from tests.support.people import Organiser
from tests.support.sales import Shop
from tests.support.shows import Show, order, put_on
from ticketing.container import Container


async def _show(organiser: Organiser, clock: Clock, **changes: Any) -> Show:
    opens = clock() + timedelta(minutes=30)
    return await put_on(
        organiser, waiting_room=True, shoppers=3, sale_opens_at=opens.isoformat(), **changes
    )


async def _join(web: Container, show: Show, how_many: int) -> list[str]:
    return [str((await web.waiting.join(show.id)).visitor) for _ in range(how_many)]


async def _ask(api: httpx.AsyncClient, show: Show, visitor: str) -> dict[str, Any]:
    answer = await api.get(f"/v1/events/{show.id}/queue/{visitor}")
    assert answer.status_code == 200, answer.text
    place: dict[str, Any] = answer.json()
    return place


async def test_only_as_many_get_in_as_there_are_slots(
    organiser: Organiser, api: httpx.AsyncClient, web: Container, clock: Clock
) -> None:
    show = await _show(organiser, clock)
    visitors = await _join(web, show, 20)
    assert (await _ask(api, show, visitors[0]))["turn"] == "early"
    clock.forward(minutes=30)
    # Everybody asks at once, several times over.
    for _ in range(3):
        places = await asyncio.gather(*(_ask(api, show, visitor) for visitor in visitors))
    assert Counter(place["turn"] for place in places) == {"inside": 3, "waiting": 17}
    waiting = sorted(place["ahead"] for place in places if place["turn"] == "waiting")
    assert waiting == list(range(17))


async def test_those_who_come_before_the_opening_are_drawn_and_later_ones_queue(
    organiser: Organiser, api: httpx.AsyncClient, web: Container, clock: Clock
) -> None:
    show = await _show(organiser, clock)
    early = await _join(web, show, 60)
    clock.forward(minutes=30)
    for visitor in early:
        await _ask(api, show, visitor)
    late = await _join(web, show, 10)
    ahead = {}
    for visitor in early + late:
        place = await _ask(api, show, visitor)
        ahead[visitor] = -1 if place["turn"] == "inside" else place["ahead"]
    order_of_early = [ahead[visitor] for visitor in early if ahead[visitor] >= 0]
    assert order_of_early != sorted(order_of_early), "the first to come were simply first"
    assert max(order_of_early) < min(ahead[visitor] for visitor in late)
    assert [ahead[visitor] for visitor in late] == sorted(ahead[visitor] for visitor in late)


async def test_the_absent_hold_up_nobody_and_keep_their_place(
    organiser: Organiser, api: httpx.AsyncClient, web: Container, clock: Clock
) -> None:
    show = await _show(organiser, clock)
    clock.forward(minutes=30)
    visitors = await _join(web, show, 8)
    places = [await _ask(api, show, visitor) for visitor in visitors]
    assert [place["turn"] for place in places[:3]] == ["inside"] * 3
    assert places[7]["ahead"] == 4
    clock.forward(seconds=60)
    assert (await _ask(api, show, visitors[7]))["ahead"] == 4
    clock.forward(seconds=60)
    # Four visitors were not heard of for two minutes. The three inside still shop.
    assert (await _ask(api, show, visitors[7]))["ahead"] == 0
    back = await _ask(api, show, visitors[4])
    assert (back["turn"], back["ahead"]) == ("waiting", 0)
    assert (await _ask(api, show, visitors[7]))["ahead"] == 1


async def test_a_pass_is_needed_and_buys_once(
    organiser: Organiser, api: httpx.AsyncClient, web: Container, clock: Clock
) -> None:
    show = await _show(organiser, clock)
    clock.forward(minutes=30)
    without = await order(api, show, places=[1])
    assert (without.status_code, without.json()["code"]) == (403, "pass_needed")
    visitor = (await _join(web, show, 1))[0]
    visitor_pass = (await _ask(api, show, visitor))["visitor_pass"]
    first = await order(api, show, places=[1], visitor_pass=visitor_pass)
    assert first.status_code == 201, first.text
    again = await order(api, show, places=[2], visitor_pass=visitor_pass)
    assert (again.status_code, again.json()["code"]) == (409, "conflict")
    await api.delete(
        f"/v1/orders/{first.json()['id']}", headers={"x-order-token": first.json()["token"]}
    )
    assert (await order(api, show, places=[2], visitor_pass=visitor_pass)).status_code == 201


async def test_a_pass_runs_out_and_is_for_one_event(
    organiser: Organiser, api: httpx.AsyncClient, web: Container, clock: Clock
) -> None:
    show, other = await _show(organiser, clock), await _show(organiser, clock)
    clock.forward(minutes=30)
    visitor_pass = (await _ask(api, show, (await _join(web, show, 1))[0]))["visitor_pass"]
    elsewhere = await order(api, other, places=[1], visitor_pass=visitor_pass)
    assert elsewhere.json()["code"] == "pass_needed"
    forged = await order(api, show, places=[1], visitor_pass=visitor_pass[:-4] + "AAAA")
    assert forged.json()["code"] == "pass_needed"
    clock.forward(minutes=10)
    late = await order(api, show, places=[1], visitor_pass=visitor_pass)
    assert late.json()["code"] == "pass_needed"


async def test_a_slot_is_given_on_as_soon_as_the_order_is_made(
    organiser: Organiser, api: httpx.AsyncClient, web: Container, clock: Clock
) -> None:
    show = await _show(organiser, clock)
    clock.forward(minutes=30)
    visitors = await _join(web, show, 4)
    places = [await _ask(api, show, visitor) for visitor in visitors]
    assert places[3]["turn"] == "waiting"
    await order(api, show, places=[1], visitor_pass=places[0]["visitor_pass"])
    assert (await _ask(api, show, visitors[3]))["turn"] == "inside"


async def test_whoever_waits_is_told_how_many_places_are_left(
    organiser: Organiser,
    api: httpx.AsyncClient,
    web: Container,
    clock: Clock,
    superuser: asyncpg.Connection,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """So that nobody stands in line for half an hour for something that is sold out."""
    # It may be a second old, and this test does not wait a second.
    monkeypatch.setattr(web.catalogue._availability, "_seconds", -1)
    show = await _show(organiser, clock)
    clock.forward(minutes=30)
    visitors = await _join(web, show, 5)
    first, *_ = [await _ask(api, show, visitor) for visitor in visitors[:3]]
    assert (first["turn"], first["places_left"]) == ("inside", None)
    await order(api, show, places=[1, 2], visitor_pass=first["visitor_pass"])
    place = await _ask(api, show, visitors[4])
    free = "SELECT count(*) FROM event_places WHERE event_id = $1 AND status = 'free'"
    left = await superuser.fetchval(free, show.id)
    assert (place["turn"], place["places_left"]) == ("waiting", left)


async def test_a_stranger_has_no_place_in_the_line(
    organiser: Organiser, api: httpx.AsyncClient, clock: Clock
) -> None:
    show = await _show(organiser, clock)
    assert (await _ask(api, show, str(uuid4())))["turn"] == "unknown"
    plain = await put_on(organiser)
    refused = await api.post(f"/v1/events/{plain.id}/queue")
    assert refused.status_code == 409


async def test_late_money_for_an_order_whose_pass_is_in_use_again(
    organiser: Organiser,
    shop: Shop,
    web: Container,
    clock: Clock,
    superuser: asyncpg.Connection,
) -> None:
    """The hold ran out, the visitor bought other places with the same pass, and then the money
    for the first ones came."""
    show = await _show(organiser, clock)
    clock.forward(minutes=30)
    visitor = (await _join(web, show, 1))[0]
    visitor_pass = (await _ask(shop.api, show, visitor))["visitor_pass"]
    first = await shop.hold(show, [1], visitor_pass=visitor_pass)
    form = await first.form("monobank")
    # With a hold shorter than the ten minutes a pass is good for.
    await superuser.execute(
        "UPDATE orders SET hold_expires_at = $2 WHERE id = $1", first.id, clock()
    )
    assert await shop.worker.orders.expire(organiser.id, first.id)
    second = await shop.hold(show, [2], visitor_pass=visitor_pass)
    await shop.providers.pay(form)
    await shop.worker.payments.handle_callbacks()
    assert (await first.see())["status"] == "paid"
    assert (await second.see())["status"] == "reserved"
