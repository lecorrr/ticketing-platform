"""What comes after the sale, for hundreds at once: `make evening ORDERS=200`. Two events are sold.
For one the doors open, and each ticket is shown at two of them in the same moment. The other is
cancelled, and everybody has to get their money back, once."""

import argparse
import asyncio
import sys
import time
from collections import Counter
from collections.abc import Sequence
from datetime import UTC, datetime, timedelta
from itertools import count
from uuid import uuid4

import httpx

from scripts.drill import pairs_in
from scripts.load import Spread, offer
from scripts.stand import (
    PATIENCE_S,
    SHOP,
    Buyer,
    Patient,
    StandError,
    deadlocks,
    demo_only,
    new_organiser,
    query,
    ticketing,
)
from simulators.organiser import Organiser, RefusedError
from tests.support.papers import codes_in

# For both events together, which is what four processors sell without asking anybody to wait.
ORDERS_A_SECOND = 16
DOORS = 8


async def sell(event: str, how_many: int, network: Patient, addresses: "count[int]") -> list[Buyer]:
    pairs = await pairs_in(event)

    async def one(number: int) -> Buyer:
        await asyncio.sleep(2 * number / ORDERS_A_SECOND)
        # Limits are per address.
        address = next(addresses)
        api = httpx.AsyncClient(
            base_url=SHOP,
            transport=network,
            timeout=30,
            headers={"x-forwarded-for": f"10.66.{address >> 8}.{address & 255}"},
        )
        buyer = Buyer(api, f"{uuid4().hex}@example.com")
        await buyer.hold(event, places=pairs[number])
        await buyer.pay("liqpay" if number % 3 else "monobank")
        await buyer.gets_tickets(within_s=PATIENCE_S)
        return buyer

    return await asyncio.gather(*(one(number) for number in range(how_many)))


async def open_doors(owner: Organiser, event: str, codes: Sequence[str]) -> list[float]:
    """How long each scan took, in milliseconds."""
    took_ms: list[float] = []
    said: dict[str, list[str]] = {code: [] for code in codes}

    async def door(line: Sequence[str]) -> None:
        for code in line:
            now = datetime.now(tz=UTC).isoformat()
            scan = {"id": str(uuid4()), "code": code, "scanned_at": now}
            began = time.monotonic()
            [answer] = await owner.call("POST", f"/v1/door/events/{event}/scans", {"scans": [scan]})
            took_ms.append((time.monotonic() - began) * 1000)
            said[code].append(answer["outcome"])

    lines = [codes[number :: DOORS // 2] for number in range(DOORS // 2)]
    await asyncio.gather(*(door(line) for line in lines for _ in range(2)))
    seen = Counter(" + ".join(sorted(outcomes)) for outcomes in said.values())
    if seen != {"admitted + already_used": len(codes)}:
        raise StandError(f"shown at two doors at once, the tickets were {dict(seen)}")
    return took_ms


async def call_off(owner: Organiser, event: str, orders: int) -> tuple[float, float]:
    """After how many seconds everybody had the money, and everybody the letter about it."""
    began = time.monotonic()
    await owner.call("POST", f"/v1/organiser/events/{event}/cancel")
    paid_back_s = 0.0
    while time.monotonic() - began < 180:
        [[owed, unwritten]] = await asyncio.to_thread(
            query,
            f"""
            SELECT (SELECT count(*) FROM payments JOIN orders ON orders.id = payments.order_id
                    WHERE event_id = '{event}' AND payments.status = 'succeeded'
                      AND amount_kop <> (SELECT coalesce(sum(refunds.amount_kop), 0) FROM refunds
                                         WHERE payment_id = payments.id
                                           AND refunds.status = 'succeeded')),
                   {orders} - (SELECT count(*) FROM letters JOIN orders ON orders.id = about_id
                               WHERE event_id = '{event}' AND kind = 'event_cancelled'
                                 AND letters.status = 'sent')
            """,  # noqa: S608 - our own id
        )
        if owed == "0" and not paid_back_s:
            paid_back_s = time.monotonic() - began
        if owed == unwritten == "0":
            return paid_back_s, time.monotonic() - began
        await asyncio.sleep(0.5)
    raise StandError(f"three minutes later {owed} wait for money and {unwritten} for a letter")


async def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--orders", type=int, default=200, help="for each of the two events")
    orders = parser.parse_args().orders
    before = deadlocks()
    network, addresses = Patient(), count()
    async with new_organiser("Вечір") as owner:
        tonight = await offer(owner, 2 * orders + 40, starts_in=timedelta(hours=2))
        another = await offer(owner, 2 * orders + 40, starts_in=timedelta(days=9))
        print(f"{orders} orders for each of two events", flush=True)
        visitors, _ = await asyncio.gather(
            sell(tonight, orders, network, addresses), sell(another, orders, network, addresses)
        )
        papers = [await visitor.tickets() for visitor in visitors]
        codes = [code for pdf in papers for code in codes_in(pdf)]
        began = time.monotonic()
        took_ms = await open_doors(owner, tonight, codes)
        a_second = len(took_ms) / (time.monotonic() - began)
        paid_back_s, written_s = await call_off(owner, another, orders)
    await network.hang_up()
    print(f"\n{'':34}median    19/20  99/100     max   milliseconds")
    print(f"one scan at the door           {Spread.of(took_ms)}")
    print(f"\nscans a second                  {a_second:.0f}")
    print(f"tickets shown at two doors      {len(codes)}, and each let in one person")
    print(
        f"everybody had the money after   {paid_back_s:.0f} s, and the letter after {written_s:.0f}"
    )
    print(f"deadlocks in the database       {(locked := deadlocks() - before)}")
    print(ticketing("verify").strip())
    return 1 if locked else 0


if __name__ == "__main__":
    demo_only()
    try:
        sys.exit(asyncio.run(main()))
    except (StandError, RefusedError, httpx.HTTPError) as error:
        sys.exit(f"FAILED: {error}")
