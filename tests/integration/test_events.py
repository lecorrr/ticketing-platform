"""Halls and events, and what the public sees of them."""

import asyncio
import json
from collections.abc import AsyncIterator
from contextlib import AsyncExitStack, asynccontextmanager
from datetime import timedelta
from typing import Any
from uuid import uuid4

import httpx
import pytest

from tests.integration.conftest import NewOrganiser
from tests.support.clock import Clock
from tests.support.people import Organiser
from tests.support.shows import PLAN, SEATS, order, put_on, taken_places
from tests.support.statements import statements
from ticketing.container import Container
from ticketing.core.errors import BusyError
from ticketing.store.live import LiveMap


async def add_hall(organiser: Organiser, **changes: Any) -> httpx.Response:
    hall = {"name": "Hall", "city": "Одеса", "address": "вул. Чайковського, 1", "plan": PLAN}
    return await organiser.owner.post("/v1/organiser/halls", hall | changes)


async def draft(organiser: Organiser, **changes: Any) -> httpx.Response:
    now = organiser.container.clock()
    hall = (await add_hall(organiser, name=f"Hall {uuid4()}")).json()["id"]
    body = {
        "hall_id": hall,
        "title": "Щедрик",
        "starts_at": (now + timedelta(days=5)).isoformat(),
        "sale_opens_at": (now + timedelta(days=1)).isoformat(),
        "sale_closes_at": (now + timedelta(days=5)).isoformat(),
        "zones": [
            {
                "name": "Усі",
                "price_kop": 10000,
                "covers": [{"section": "Партер"}],
            },
            {"name": "Стоячі", "price_kop": 5000, "covers": [{"section": "Фан-зона"}]},
        ],
    }
    return await organiser.owner.post("/v1/organiser/events", body | changes)


async def test_a_hall_is_drawn_from_its_plan(organiser: Organiser) -> None:
    added = await add_hall(organiser)
    assert added.status_code == 201
    [hall] = (await organiser.owner.get("/v1/organiser/halls")).json()
    assert (hall["id"], hall["capacity"]) == (added.json()["id"], 80)
    again = await add_hall(organiser)
    assert (again.status_code, again.json()["code"]) == (409, "conflict")


@pytest.mark.parametrize(
    ("plan", "code"),
    [
        ([], 422),
        ([{"name": "A"}], 422),
        ([{"name": "A", "standing": 5, "rows": [{"label": "1", "seats": ["1-5"]}]}], 422),
        ([{"name": "A", "rows": [{"label": "1", "seats": ["5-1"]}]}], 422),
        ([{"name": "A", "standing": 5}, {"name": "A", "standing": 5}], 422),
        ([{"name": "A", "standing": 5, "colour": "red"}], 422),
    ],
)
async def test_a_plan_that_makes_no_sense_is_refused(
    organiser: Organiser, plan: list[Any], code: int
) -> None:
    assert (await add_hall(organiser, plan=plan)).status_code == code


async def test_a_draft_is_nobodys_business(organiser: Organiser, api: httpx.AsyncClient) -> None:
    event = (await draft(organiser)).json()["id"]
    for path in ("", "/map", "/availability"):
        assert (await api.get(f"/v1/events/{event}{path}")).status_code == 404
    assert (await organiser.owner.post(f"/v1/organiser/events/{event}/publish")).status_code == 204
    seen = (await api.get(f"/v1/events/{event}")).json()
    assert (seen["title"], len(seen["zones"])) == ("Щедрик", 2)
    twice = await organiser.owner.post(f"/v1/organiser/events/{event}/publish")
    assert twice.status_code == 204, "pressing the button again does no harm"


@pytest.mark.parametrize(
    "changes",
    [
        {"title": ""},
        {"title": "Two\r\nBcc: somebody@example.com"},
        {"starts_at": "2030-01-01T19:00:00"},
        {"sale_opens_at": "2031-01-01T19:00:00Z"},
        {"zones": []},
        {"zones": [{"name": "A", "price_kop": 99, "covers": [{"section": "Партер"}]}]},
        {"zones": [{"name": "A", "price_kop": 10000, "covers": [{"section": "Партер"}]}]},
        {"max_places": 21},
        {"fee_bps": 0},
    ],
)
async def test_an_event_that_cannot_be_is_refused(
    organiser: Organiser, changes: dict[str, Any]
) -> None:
    assert (await draft(organiser, **changes)).status_code == 422


async def test_what_is_on_is_listed_by_date_and_page_by_page(
    new_organiser: NewOrganiser, api: httpx.AsyncClient, clock: Clock
) -> None:
    organiser = await new_organiser()
    ids = []
    for days in (400, 401, 402):
        at = (clock() + timedelta(days=days)).isoformat()
        ids.append(str((await put_on(organiser, starts_at=at, sale_closes_at=at)).id))
    listed: list[str] = []
    cursor: str | None = None
    while True:
        query = {"limit": "2"} | ({"cursor": cursor} if cursor else {})
        page = (await api.get("/v1/events", params=query)).json()
        listed += [event["id"] for event in page["items"]]
        cursor = page["next_cursor"]
        if cursor is None:
            break
    assert len(set(listed)) == len(listed)
    assert listed[-3:] == ids


async def test_places_for_guests_are_not_for_sale(
    organiser: Organiser, api: httpx.AsyncClient
) -> None:
    show = await put_on(organiser)
    path = f"/v1/organiser/events/{show.id}/blocked-places"
    done = await organiser.owner.post(path, {"places": [1, 2], "blocked": True})
    assert done.json() == {"places": [1, 2]}
    assert (await order(api, show, places=[1])).json()["code"] == "places_taken"
    availability = (await api.get(f"/v1/events/{show.id}/availability")).json()
    assert {1, 2} <= taken_places(availability)
    await organiser.owner.post(path, {"places": [1], "blocked": False})
    bought = await order(api, show, places=[1])
    assert bought.status_code == 201
    # A place that somebody has is not taken away from them.
    assert (await organiser.owner.post(path, {"places": [1], "blocked": True})).json() == {
        "places": []
    }


async def test_a_map_does_not_change_and_can_be_kept(
    organiser: Organiser, api: httpx.AsyncClient
) -> None:
    show = await put_on(organiser)
    first = await api.get(f"/v1/events/{show.id}/map")
    assert "max-age" in first.headers["cache-control"]
    seats, standing = first.json()["sections"]
    assert [len(row["seats"]) for row in seats["rows"]] == [10, 10, 10]
    # The page finds the free ones among the standing places by their numbers.
    last_seat = max(place for row in seats["rows"] for place, _, _ in row["seats"])
    assert (standing["kind"], standing["places"]) == ("standing", 50)
    assert standing["from"] > last_seat
    again = await api.get(
        f"/v1/events/{show.id}/map", headers={"if-none-match": first.headers["etag"]}
    )
    assert (again.status_code, again.content) == (304, b"")


@pytest.mark.parametrize("what", ["", "/map", "/availability"])
async def test_a_crowd_costs_the_database_what_one_visitor_does(
    organiser: Organiser, api: httpx.AsyncClient, web: Container, what: str
) -> None:
    quiet, wanted = await put_on(organiser), await put_on(organiser)
    with statements(web) as for_one:
        assert (await api.get(f"/v1/events/{quiet.id}{what}")).status_code == 200
    with statements(web) as for_many:
        crowd = [api.get(f"/v1/events/{wanted.id}{what}") for _ in range(50)]
        assert {answer.status_code for answer in await asyncio.gather(*crowd)} == {200}
    assert len(for_many) == len(for_one) > 0


async def next_change(changes: asyncio.Queue[str | None]) -> dict[str, list[int]]:
    change = await asyncio.wait_for(changes.get(), 5)
    assert change is not None
    read: dict[str, list[int]] = json.loads(change)
    return read


@asynccontextmanager
async def listening(live: LiveMap) -> AsyncIterator[LiveMap]:
    running = asyncio.create_task(live.run())
    probe = uuid4()
    async with live.follow(probe) as heard:
        while heard.empty():
            await live.announce(probe, taken=[1])
            await asyncio.sleep(0.01)
    yield live
    running.cancel()


@pytest.fixture
async def _live_maps(web: Container) -> AsyncIterator[None]:
    async with listening(web.live):
        yield


@pytest.mark.usefixtures("_live_maps")
async def test_everybody_who_looks_sees_a_seat_go_and_come_back(
    organiser: Organiser, api: httpx.AsyncClient, web: Container
) -> None:
    show, other = await put_on(organiser), await put_on(organiser)
    async with web.live.follow(show.id) as changes, web.live.follow(other.id) as elsewhere:
        made = await order(api, show, places=[SEATS[4]])
        assert await next_change(changes) == {"taken": [SEATS[4]], "freed": []}
        token = {"x-order-token": made.json()["token"]}
        await api.delete(f"/v1/orders/{made.json()['id']}", headers=token)
        assert await next_change(changes) == {"taken": [], "freed": [SEATS[4]]}
        assert elsewhere.empty()


@pytest.mark.usefixtures("_live_maps")
async def test_what_changes_in_a_rush_goes_to_everybody_as_one_line(web: Container) -> None:
    event = uuid4()
    async with web.live.follow(event) as changes:
        for place in range(1, 101):
            await web.live.announce(event, taken=[place])
        await web.live.announce(event, freed=[7])
        taken: set[int] = set()
        lines = 0
        while taken != set(range(1, 101)) - {7}:
            change = await next_change(changes)
            taken = (taken | set(change["taken"])) - set(change["freed"])
            lines += 1
    assert lines <= 3, "thousands follow a popular event, and each line goes to every one of them"


@pytest.mark.usefixtures("_live_maps")
async def test_a_line_goes_to_a_few_at_a_time(web: Container) -> None:
    """Whoever wants to buy something gets a turn in between."""
    event = uuid4()
    async with asyncio.timeout(10), AsyncExitStack() as pages:
        followers = [await pages.enter_async_context(web.live.follow(event)) for _ in range(1000)]
        await web.live.announce(event, taken=[1])
        seen = set()
        while 1000 not in seen:
            await asyncio.sleep(0)
            seen.add(sum(not follower.empty() for follower in followers))
    assert len(seen) > 10


async def test_a_browser_that_cannot_keep_up_is_told_to_look_again(web: Container) -> None:
    event = uuid4()
    async with (
        listening(LiveMap(web.redis, web.metrics, together_s=0)) as live,
        live.follow(event) as slow,
        live.follow(event) as quick,
    ):
        for place in range(1, 251):
            await live.announce(event, taken=[place])
            assert await next_change(quick) == {"taken": [place], "freed": []}
        assert slow.get_nowait() is None
        assert slow.qsize() == 49, "what came after the resync is still told"


async def test_only_so_many_can_follow(web: Container) -> None:
    few = LiveMap(web.redis, web.metrics, max_clients=1)
    async with few.follow(uuid4()):
        with pytest.raises(BusyError, match="too many people"):
            few.refuse_if_full()
    few.refuse_if_full()
