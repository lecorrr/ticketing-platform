import asyncio
from collections import Counter
from datetime import timedelta
from typing import Any
from uuid import uuid4

import httpx

from tests.support.clock import Clock
from tests.support.people import Organiser
from tests.support.shows import Show, put_on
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


async def test_a_stranger_has_no_place_in_the_line(
    organiser: Organiser, api: httpx.AsyncClient, clock: Clock
) -> None:
    show = await _show(organiser, clock)
    assert (await _ask(api, show, str(uuid4())))["turn"] == "unknown"
    plain = await put_on(organiser)
    refused = await api.post(f"/v1/events/{plain.id}/queue")
    assert refused.status_code == 409
