import asyncio
import base64
from datetime import timedelta
from typing import Any
from uuid import uuid4

import httpx
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

from tests.integration.conftest import NewOrganiser
from tests.support.clock import Clock
from tests.support.papers import codes_in
from tests.support.people import Organiser, Person
from tests.support.sales import Purchase, Shop
from tests.support.shows import Show, put_on
from ticketing.core.access import Role
from ticketing.core.tickets import read_code


async def tonight(organiser: Organiser, clock: Clock) -> Show:
    return await put_on(
        organiser,
        starts_at=(clock() + timedelta(hours=3)).isoformat(),
        sale_closes_at=(clock() + timedelta(hours=3)).isoformat(),
    )


async def codes_of(shop: Shop, purchase: Purchase) -> list[str]:
    paper = await shop.api.get(f"/v1/orders/{purchase.id}/tickets.pdf", headers=purchase.headers)
    assert paper.status_code == 200, paper.text
    return codes_in(paper.content)


async def scan(person: Person, show: Show, *codes: str, **more: Any) -> list[dict[str, Any]]:
    scans = [
        {"id": str(uuid4()), "code": code, "scanned_at": person.container.clock().isoformat()}
        | more
        for code in codes
    ]
    answer = await person.post(f"/v1/door/events/{show.id}/scans", {"scans": scans})
    assert answer.status_code == 200, answer.text
    results: list[dict[str, Any]] = answer.json()
    return results


async def test_a_ticket_opens_the_door_once(organiser: Organiser, shop: Shop, clock: Clock) -> None:
    show = await tonight(organiser, clock)
    door = await organiser.member(Role.DOOR)
    code, _ = await codes_of(shop, await shop.buy(show, [1, 2]))
    [first] = await scan(door, show, code)
    assert first["outcome"] == "admitted"
    assert (first["section"], first["row"], first["seat"]) == ("Партер", "1", "1")
    clock.forward(minutes=1)
    [second] = await scan(door, show, code)
    assert (second["outcome"], second["used_at"] is not None) == ("already_used", True)
    listed = (await door.get(f"/v1/door/events/{show.id}")).json()
    assert (listed["admitted"], listed["tickets"]) == (1, 2)
    assert [ticket["status"] for ticket in listed["not_welcome"]] == ["used"]


async def test_ten_copies_of_a_ticket_at_ten_doors(
    organiser: Organiser, shop: Shop, clock: Clock
) -> None:
    show = await tonight(organiser, clock)
    door = await organiser.member(Role.DOOR)
    [code] = await codes_of(shop, await shop.buy(show, [1]))
    results = await asyncio.gather(*(scan(door, show, code) for _ in range(10)))
    outcomes = [result[0]["outcome"] for result in results]
    assert sorted(outcomes) == ["admitted"] + ["already_used"] * 9


async def test_what_does_not_open_the_door(
    organiser: Organiser, new_organiser: NewOrganiser, shop: Shop, clock: Clock
) -> None:
    show = await tonight(organiser, clock)
    other_night = await tonight(organiser, clock)
    neighbour = await new_organiser()
    door = await organiser.member(Role.DOOR)
    purchase = await shop.buy(show, [1])
    [code] = await codes_of(shop, purchase)
    [elsewhere] = await codes_of(shop, await shop.buy(other_night, [1]))
    [next_door] = await codes_of(shop, await shop.buy(await tonight(neighbour, clock), [1]))
    await purchase.refund()
    results = await scan(
        door, show, code, elsewhere, next_door, code[:-6] + "AAAAAA", "https://example.com/menu"
    )
    assert [result["outcome"] for result in results] == [
        "void",
        "wrong_event",
        "wrong_event",
        "forged",
        "forged",
    ]


async def test_a_phone_without_a_connection(organiser: Organiser, shop: Shop, clock: Clock) -> None:
    """It lets people in by itself and hands its scans in later, twice because the first answer
    got lost."""
    show = await tonight(organiser, clock)
    door = await organiser.member(Role.DOOR)
    codes = await codes_of(shop, await shop.buy(show, [1, 2, 3]))
    while_offline = clock() - timedelta(minutes=20)
    batch = {
        "scans": [
            {
                "id": str(uuid4()),
                "code": code,
                "scanned_at": while_offline.isoformat(),
                "offline": True,
            }
            for code in codes
        ]
    }
    path = f"/v1/door/events/{show.id}/scans"
    first, again = [(await door.post(path, batch)).json() for _ in range(2)]
    assert [result["outcome"] for result in first] == ["admitted"] * 3
    assert [result["outcome"] for result in again] == ["admitted"] * 3
    listed = (await door.get(f"/v1/door/events/{show.id}")).json()
    assert listed["admitted"] == 3
    # Somebody with a copy came in through another door in the meantime.
    [copy] = await scan(door, show, codes[0], offline=True)
    assert copy["outcome"] == "already_used"
    assert copy["used_at"].startswith(while_offline.isoformat()[:19])


async def test_the_same_invented_code_sent_twice_at_once(
    organiser: Organiser, shop: Shop, clock: Clock
) -> None:
    show = await tonight(organiser, clock)
    door = await organiser.member(Role.DOOR)
    batch = {"scans": [{"id": str(uuid4()), "code": "T1.x", "scanned_at": clock().isoformat()}]}
    path = f"/v1/door/events/{show.id}/scans"
    answers = await asyncio.gather(*(door.post(path, batch) for _ in range(5)))
    assert {answer.status_code for answer in answers} == {200}


async def test_a_phone_can_check_codes_by_itself(
    organiser: Organiser, shop: Shop, clock: Clock
) -> None:
    show = await tonight(organiser, clock)
    door = await organiser.member(Role.DOOR)
    [code] = await codes_of(shop, await shop.buy(show, [1]))
    listed = (await door.get(f"/v1/door/events/{show.id}")).json()
    key = Ed25519PublicKey.from_public_bytes(base64.urlsafe_b64decode(listed["public_key"] + "="))
    read = read_code(code)
    assert read is not None
    claim, signature = read
    assert claim.event_id == show.id
    key.verify(signature, claim.to_bytes())


async def test_the_doorkeepers_list_is_short(
    organiser: Organiser, api: httpx.AsyncClient, clock: Clock
) -> None:
    show = await tonight(organiser, clock)
    await put_on(organiser)  # in a month
    door = await organiser.member(Role.DOOR)
    events = (await door.get("/v1/door/events")).json()
    assert [event["id"] for event in events] == [str(show.id)]
    refused = await door.get(f"/v1/organiser/events/{show.id}/orders")
    assert refused.status_code == 403


async def test_used_tickets_of_a_cancelled_event_are_paid_back_too(
    organiser: Organiser, shop: Shop, clock: Clock
) -> None:
    show = await tonight(organiser, clock)
    purchase = await shop.buy(show, [1, 2])
    code, _ = await codes_of(shop, purchase)
    await scan(await organiser.member(Role.DOOR), show, code)
    refused = await purchase.refund([1, 2])
    assert (refused.status_code, refused.json()["code"]) == (409, "conflict")
    await organiser.owner.post(f"/v1/organiser/events/{show.id}/cancel")
    assert await shop.worker.refunds.refund_event(organiser.id, show.id) == 1
    seen = await purchase.own()
    assert seen["status"] == "refunded"
    assert seen["refunds"][0]["tickets_kop"] + seen["refunds"][0]["fee_kop"] == 105000


async def test_an_organisers_figures(organiser: Organiser, shop: Shop, clock: Clock) -> None:
    show = await tonight(organiser, clock)
    purchase = await shop.buy(show, [1, 2])
    await shop.buy(show, [3])
    await shop.hold(show, [4])
    await purchase.refund([1])
    refund = (await purchase.own())["refunds"][0]
    await shop.worker.refunds.send(organiser.id, refund["id"])
    codes = await codes_of(shop, purchase)
    await scan(await organiser.member(Role.DOOR), show, codes[0])
    answer = await organiser.owner.get(f"/v1/organiser/events/{show.id}/report")
    assert answer.status_code == 200, answer.text
    report = answer.json()
    seated, standing = report["zones"]
    assert (seated["free"], seated["held"], seated["sold"]) == (27, 1, 2)
    assert (standing["places"], standing["free"]) == (50, 50)
    assert [(day["orders"], day["tickets"]) for day in report["days"]] == [(2, 3)]
    assert (report["admitted"], report["tickets"]) == (1, 2)
    assert report["settlement"] == {
        "sold_kop": 150000,
        "refunded_kop": 50000,
        "owed_to_organiser_kop": 100000,
        "fees_kop": 5000,
        "owed_to_buyers_kop": 0,
    }
