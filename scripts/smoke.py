"""One evening on the running system, from the organiser's invitation to the door, with everything
real except the payment providers, the tax service and the buyers' mailboxes: `make smoke`."""

import asyncio
import sys
import time
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import uuid4

import httpx

from scripts.stand import (
    SHOP,
    Buyer,
    StandError,
    demo_only,
    eventually,
    letters_to,
    new_organiser,
    receipts_waiting,
    ticketing,
)
from simulators.organiser import Organiser, RefusedError
from tests.support.papers import codes_in

HALL: list[dict[str, Any]] = [
    {"name": "Партер", "rows": [{"label": "1", "seats": ["1-5", "6-10"]}]},
    {"name": "Фан-зона", "standing": 20},
]
ZONES: list[dict[str, Any]] = [
    {"name": "Партер", "price_kop": 50000, "covers": [{"section": "Партер"}]},
    {"name": "Фан-зона", "price_kop": 20000, "covers": [{"section": "Фан-зона"}]},
]


class Steps:
    def __init__(self) -> None:
        self._last = time.monotonic()

    def done(self, what: str) -> None:
        now = time.monotonic()
        print(f"  ok  {now - self._last:5.2f} s  {what}")
        self._last = now


def expect(true: object, otherwise: str) -> None:
    if not true:
        raise StandError(otherwise)


async def main() -> int:
    steps = Steps()
    ticketing("doctor")
    steps.done("the settings are good, and everything the program needs answers")
    async with httpx.AsyncClient(base_url=SHOP, timeout=20) as api:
        owner = await new_organiser(api, "Проба")
        steps.done("an organiser accepts the invitation and sets up a second factor")
        hall = await owner.add_hall(f"Hall {uuid4().hex[:6]}", "Київ", "вул. Проби, 1", HALL)
        event = await owner.put_on("Пробний концерт", hall, ZONES, starts_in=timedelta(hours=2))
        steps.done("puts an event on sale")
        first = await _buys_seats(api, event, steps)
        second = await _changes_the_card(api, event, steps)
        await _papers(api, owner, first, steps)
        await _door(api, owner, event, first, steps)
        await _refund(api, owner, event, second, steps)
        report = await owner.call("GET", f"/v1/organiser/events/{event}/report")
        expect([zone["sold"] for zone in report["zones"]] == [2, 0], f"the report: {report}")
        steps.done("the report shows two sold seats")
    print("    ", ticketing("verify").strip())
    return 0


async def _buys_seats(api: httpx.AsyncClient, event: str, steps: Steps) -> Buyer:
    buyer = Buyer(api, f"{uuid4().hex}@example.com")
    async with api.stream("GET", f"/v1/events/{event}/live") as live:
        lines = live.aiter_lines()
        await anext(lines)
        await buyer.hold(event, places=[1, 2])
        rival = Buyer(api, f"{uuid4().hex}@example.com")
        try:
            await rival.hold(event, places=[2, 3])
        except httpx.HTTPStatusError as error:
            expect(error.response.status_code == 409, f"a taken seat: {error.response.text}")
        else:
            raise StandError("a seat was held twice")
        steps.done("two seats are held, and somebody else is refused one of them")
        async with asyncio.timeout(5):
            while "taken" not in await anext(lines):
                pass
        steps.done("everybody who looks at the seat map sees it")
    await buyer.pay("liqpay")
    await buyer.reaches("paid")
    steps.done("paid with LiqPay; its callback made the order paid")
    return buyer


async def _changes_the_card(api: httpx.AsyncClient, event: str, steps: Steps) -> Buyer:
    zones = (await api.get(f"/v1/events/{event}")).json()["zones"]
    standing = next(zone["id"] for zone in zones if zone["name"] == "Фан-зона")
    buyer = Buyer(api, f"{uuid4().hex}@example.com")
    await buyer.hold(event, zone_id=standing, quantity=2)
    await buyer.pay("monobank", "failure")
    await buyer.pay("liqpay")
    await buyer.reaches("paid")
    steps.done("a card declined by monobank, and the same order paid with LiqPay")
    return buyer


async def _papers(api: httpx.AsyncClient, owner: Organiser, buyer: Buyer, steps: Steps) -> None:
    async with httpx.AsyncClient(timeout=10) as outside:

        async def letter() -> bool:
            return any(found["Attachments"] for found in await letters_to(outside, buyer.email))

        await eventually("the letter with the tickets", letter)
    steps.done("the letter with the tickets has come")

    async def receipt() -> bool:
        order = await owner.call("GET", f"/v1/organiser/orders/{buyer.order_id}")
        return any(found["status"] == "done" for found in order["receipts"])

    # After a rush they stand in line: the tax service takes about forty a minute.
    if (ahead := receipts_waiting()) > 20:
        steps.done(f"{ahead} receipts are in line at the tax service; not waited for")
        return
    await eventually("the fiscal receipt", receipt, within_s=20 + 2 * ahead)
    steps.done("the tax service has the receipt")


async def _door(
    api: httpx.AsyncClient, owner: Organiser, event: str, buyer: Buyer, steps: Steps
) -> None:
    codes = codes_in(await buyer.tickets())
    expect(len(codes) == 2, f"{len(codes)} tickets instead of two")

    async def scan(code: str) -> str:
        now = datetime.now(tz=UTC).isoformat()
        one = {"id": str(uuid4()), "code": code, "scanned_at": now}
        answer = await owner.call("POST", f"/v1/door/events/{event}/scans", {"scans": [one]})
        return str(answer[0]["outcome"])

    seen = [await scan(codes[0]), await scan(codes[0]), await scan(codes[1])]
    expect(seen == ["admitted", "already_used", "admitted"], f"the door says {seen}")
    steps.done("the door lets each ticket in once")


async def _refund(
    api: httpx.AsyncClient, owner: Organiser, event: str, buyer: Buyer, steps: Steps
) -> None:
    async def free_places() -> int:
        found = (await api.get(f"/v1/events/{event}/availability")).json()
        return sum(found["free"].values())

    before = await free_places()
    answer = await api.post(
        f"/v1/organiser/orders/{buyer.order_id}/refunds",
        json={"places": None},
        headers={"authorization": f"Bearer {owner.token}", "idempotency-key": str(uuid4())},
    )
    expect(answer.status_code == 202, f"the refund: {answer.text}")
    await buyer.reaches("refunded")

    async def back() -> bool:
        return await free_places() == before + 2

    await eventually("the places are back on sale", back)
    steps.done("the money goes back and the places are on sale again")


if __name__ == "__main__":
    demo_only()
    print(f"A smoke test of {SHOP}")
    try:
        sys.exit(asyncio.run(main()))
    except (StandError, RefusedError, httpx.HTTPError) as error:
        sys.exit(f"FAILED: {error}")
