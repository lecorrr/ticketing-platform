import asyncio
from collections import Counter
from uuid import uuid4

import asyncpg
import httpx

from tests.support.clock import Clock
from tests.support.people import Organiser
from tests.support.shows import SEATS, order, put_on, see, taken_places
from tests.support.statements import statements
from ticketing.container import Container


async def test_places_are_held_with_their_price_and_fee(
    organiser: Organiser, api: httpx.AsyncClient
) -> None:
    show = await put_on(organiser)
    made = await order(api, show, places=[1, 2])
    assert made.status_code == 201, made.text
    seen = await see(api, made)
    assert seen["status"] == "reserved"
    assert (seen["tickets_kop"], seen["fee_kop"], seen["total_kop"]) == (100000, 5000, 105000)
    assert [(line["row"], line["seat"]) for line in seen["lines"]] == [("1", "1"), ("1", "2")]


async def test_one_taken_place_refuses_the_whole_order(
    organiser: Organiser, api: httpx.AsyncClient, superuser: asyncpg.Connection
) -> None:
    show = await put_on(organiser)
    assert (await order(api, show, places=[2])).status_code == 201
    refused = await order(api, show, places=[1, 2, 3])
    assert (refused.status_code, refused.json()["code"]) == (409, "places_taken")
    assert refused.json()["places"] == [2]
    held = await superuser.fetchval(
        "SELECT count(*) FROM event_places WHERE event_id = $1 AND status = 'held'", show.id
    )
    assert held == 1, "the refused order kept some of its places"


async def test_of_fifty_buyers_who_want_the_same_seats_one_gets_them(
    organiser: Organiser, api: httpx.AsyncClient
) -> None:
    show = await put_on(organiser)
    answers = await asyncio.gather(*(_from_elsewhere(api, show, [3, 4]) for _ in range(50)))
    assert Counter(answer.status_code for answer in answers) == {201: 1, 409: 49}


async def _from_elsewhere(api: httpx.AsyncClient, show, places=None, **more) -> httpx.Response:  # type: ignore[no-untyped-def]
    """An order from an address of its own, so that the limit per address stays out of the way."""
    transport = httpx.ASGITransport(
        app=api._transport.app,  # type: ignore[attr-defined]
        client=(f"198.51.100.{uuid4().int % 250}-{uuid4().hex}", 1),
    )
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as other:
        return await order(other, show, places=places, **more)


async def test_a_crowd_that_wants_pairs_never_gets_a_seat_twice(
    organiser: Organiser, api: httpx.AsyncClient, superuser: asyncpg.Connection
) -> None:
    """Thirty seats and a hundred people asking for two side by side, over and over."""
    show = await put_on(organiser)

    async def buyer() -> list[int]:
        for _ in range(20):
            made = await _from_elsewhere(api, show, zone=show.seated, quantity=2)
            if made.status_code == 201:
                return [line["place"] for line in (await see(api, made))["lines"]]
            assert made.json()["code"] in {"sold_out", "busy"}, made.text
            if made.json()["code"] == "sold_out":
                return []
        return []

    pairs = [pair for pair in await asyncio.gather(*(buyer() for _ in range(100))) if pair]
    sold = [place for pair in pairs for place in pair]
    assert len(sold) == len(set(sold)), "a seat was held for two people"
    assert set(sold) <= set(SEATS)
    assert all(second == first + 1 for first, second in pairs), "a pair is not side by side"
    held = await superuser.fetchval(
        "SELECT count(*) FROM event_places WHERE event_id = $1 AND status = 'held'", show.id
    )
    assert held == len(sold)
    # Two seats of a row of five stay empty at worst: 28 of 30 can go in pairs.
    assert len(sold) >= 26


async def test_standing_room_sells_out_exactly(
    organiser: Organiser, api: httpx.AsyncClient
) -> None:
    show = await put_on(organiser)
    answers = await asyncio.gather(
        *(_from_elsewhere(api, show, zone=show.standing, quantity=1) for _ in range(80))
    )
    assert Counter(answer.status_code for answer in answers) == {201: 50, 409: 30}


async def test_a_repeated_request_gets_the_same_order(
    organiser: Organiser, api: httpx.AsyncClient
) -> None:
    show = await put_on(organiser)
    key, email = uuid4(), "lesia@example.com"
    answers = await asyncio.gather(
        *(order(api, show, places=[1], email=email, key=key) for _ in range(8))
    )
    assert {answer.status_code for answer in answers} == {201}
    assert len({(answer.json()["id"], answer.json()["token"]) for answer in answers}) == 1
    other = await order(api, show, places=[2], email=email, key=key)
    assert (other.status_code, other.json()["code"]) == (422, "invalid_request")


async def test_a_buyer_cannot_pass_the_limit_with_many_requests_at_once(
    organiser: Organiser, api: httpx.AsyncClient
) -> None:
    show = await put_on(organiser, max_places=4)
    answers = await asyncio.gather(
        *(
            order(api, show, places=[2 * i + 13, 2 * i + 14], email="one@example.com")
            for i in range(5)
        )
    )
    assert sorted(answer.status_code for answer in answers) == [201, 201, 409, 409, 409]
    assert {a.json()["code"] for a in answers if a.status_code == 409} == {"buyer_limit"}


async def test_places_come_back_when_the_time_to_pay_runs_out(
    organiser: Organiser, api: httpx.AsyncClient, worker: Container, clock: Clock
) -> None:
    show = await put_on(organiser)
    made = await order(api, show, places=[5])
    organiser_id = organiser.id
    assert not await worker.orders.expire(organiser_id, made.json()["id"]), "expired too early"
    clock.forward(minutes=11)
    assert await worker.orders.expire(organiser_id, made.json()["id"])
    assert (await see(api, made))["status"] == "expired"
    assert (await order(api, show, places=[5])).status_code == 201


async def test_a_buyer_lets_places_go(organiser: Organiser, api: httpx.AsyncClient) -> None:
    show = await put_on(organiser)
    made = await order(api, show, places=[1, 2])
    path, token = f"/v1/orders/{made.json()['id']}", {"x-order-token": made.json()["token"]}
    assert (await api.delete(path, headers=token)).status_code == 204
    assert (await api.delete(path, headers=token)).status_code == 204, "the second time is fine"
    assert (await order(api, show, places=[1, 2])).status_code == 201


async def test_an_order_opens_only_with_its_own_token(
    organiser: Organiser, api: httpx.AsyncClient
) -> None:
    show = await put_on(organiser)
    first, second = await order(api, show, places=[1]), await order(api, show, places=[2])
    path = f"/v1/orders/{first.json()['id']}"
    for headers in ({}, {"x-order-token": "guess"}, {"x-order-token": second.json()["token"]}):
        assert (await api.get(path, headers=headers)).status_code == 404
        assert (await api.delete(path, headers=headers)).status_code == 404


async def test_nothing_is_sold_outside_the_sale(
    organiser: Organiser, api: httpx.AsyncClient, clock: Clock
) -> None:
    show = await put_on(
        organiser,
        sale_opens_at=(clock() + _hours(1)).isoformat(),
        sale_closes_at=(clock() + _hours(2)).isoformat(),
    )
    early = await order(api, show, places=[1])
    assert (early.status_code, early.json()["code"]) == (409, "sale_closed")
    clock.forward(hours=1)
    assert (await order(api, show, places=[1])).status_code == 201
    clock.forward(hours=1)
    assert (await order(api, show, places=[2])).json()["code"] == "sale_closed"


def _hours(number: int):  # type: ignore[no-untyped-def]
    from datetime import timedelta

    return timedelta(hours=number)


async def test_the_map_and_what_is_free(
    organiser: Organiser, api: httpx.AsyncClient, web: Container
) -> None:
    show = await put_on(organiser)
    await order(api, show, places=[1, 33])
    seat_map = await api.get(f"/v1/events/{show.id}/map")
    parterre, standing = seat_map.json()["sections"]
    assert [seat[0] for row in parterre["rows"] for seat in row["seats"]] == SEATS
    assert standing["places"] == 50
    kept = await api.get(
        f"/v1/events/{show.id}/map", headers={"if-none-match": seat_map.headers["etag"]}
    )
    assert kept.status_code == 304
    free = (await api.get(f"/v1/events/{show.id}/availability")).json()
    assert taken_places(free) == {1, 33}
    assert free["free"] == {str(show.seated): 28, str(show.standing): 50}


async def test_looking_at_an_order_again_costs_little(
    organiser: Organiser, api: httpx.AsyncClient, web: Container
) -> None:
    """While they wait for their tickets, buyers ask every second."""
    show = await put_on(organiser)
    made = (await order(api, show, places=[SEATS[0]])).json()
    token = {"x-order-token": made["token"]}
    first = await api.get(f"/v1/orders/{made['id']}", headers=token)
    with statements(web) as sent:
        again = await api.get(f"/v1/orders/{made['id']}", headers=token)
    assert (again.status_code, again.json()) == (200, first.json())
    assert len(sent) == 4, "whose rows to show, the order with its event, places, payments"


async def test_blocked_places_are_not_sold(organiser: Organiser, api: httpx.AsyncClient) -> None:
    show = await put_on(organiser)
    path = f"/v1/organiser/events/{show.id}/blocked-places"
    blocked = await organiser.owner.post(path, {"places": [1, 2], "blocked": True})
    assert blocked.json()["places"] == [1, 2]
    assert (await order(api, show, places=[1])).status_code == 409
    await organiser.owner.post(path, {"places": [1], "blocked": False})
    assert (await order(api, show, places=[1])).status_code == 201
