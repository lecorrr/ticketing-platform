"""Tickets go on sale and a crowd arrives: `make load BUYERS=2000 WITHIN=30`. Prints what the crowd
saw, what the system did with it, and whether the books are right afterwards."""

import argparse
import asyncio
import json
import sys
import time
from datetime import timedelta
from typing import Any
from uuid import uuid4

import httpx

from scripts.stand import (
    SHOP,
    StandError,
    compose,
    demo_only,
    new_organiser,
    query,
    receipts_waiting,
    ticketing,
)
from simulators.organiser import RefusedError


def hall(seats: int) -> list[dict[str, Any]]:
    """Rows of forty with an aisle in the middle, forty rows to a section."""
    rows = [{"label": str(n + 1), "seats": ["1-20", "21-40"]} for n in range(seats // 40)]
    return [
        {"name": f"Сектор {number + 1}", "rows": rows[start : start + 40]}
        for number, start in enumerate(range(0, len(rows), 40))
    ]


async def put_on(seats: int, *, shoppers: int) -> str:
    async with httpx.AsyncClient(base_url=SHOP, timeout=60) as api:
        owner = await new_organiser(api, "Навантаження")
        plan = hall(seats)
        place = await owner.add_hall(f"Hall {uuid4().hex[:6]}", "Київ", "вул. Черги, 1", plan)
        zones = [
            {"name": part["name"], "price_kop": 50000, "covers": [{"section": part["name"]}]}
            for part in plan
        ]
        return await owner.put_on(
            "Навантаження",
            place,
            zones,
            starts_in=timedelta(days=30),
            waiting_room=shoppers > 0,
            shoppers=max(1, shoppers),
        )


def rush(event: str, *, buyers: int, within_s: int, waiting_room: bool) -> dict[str, Any]:
    settings = {
        "SHOP": "http://web:8080",
        "SIMULATORS": "http://simulators:8090",
        "EVENT": event,
        "BUYERS": str(buyers),
        "WITHIN_S": str(within_s),
        "WAITING_ROOM": "1" if waiting_room else "0",
    }
    printed = compose(
        *("run", "--rm", "--no-TTY", "load", "run", "--quiet", "--no-usage-report"),
        *(f"--env={name}={value}" for name, value in settings.items()),
        "/load/rush.js",
        # A threshold was crossed. The report shows which.
        also_fine={99},
    )
    metrics: dict[str, Any] = json.loads(printed)
    return metrics


def waiting() -> dict[str, int]:
    """Work that the crowd has left behind. Fiscal receipts are not in it: the tax service takes
    fifteen requests in ten seconds, whatever this system could do."""
    rows = query("""
        SELECT 'messages', count(*) FROM outbox WHERE published_at IS NULL
        UNION ALL SELECT 'callbacks', count(*) FROM provider_events WHERE handled_at IS NULL
        UNION ALL SELECT 'letters', count(*) FROM letters WHERE status = 'waiting'
    """)
    return {name: int(count) for name, count in rows if int(count)}


def drained(*, within_s: int) -> tuple[float, dict[str, int]]:
    """How long the background took to catch up, and what was left if it did not."""
    started = time.monotonic()
    while (left := waiting()) and time.monotonic() - started < within_s:
        time.sleep(1)
    return time.monotonic() - started, left


def until_mailed(event: str) -> str:
    """From the payment until the mail server had the tickets, the way we promise it to buyers."""
    [found] = query(f"""
        SELECT percentile_disc(0.5) WITHIN GROUP (ORDER BY took_ms),
               percentile_disc(0.95) WITHIN GROUP (ORDER BY took_ms),
               percentile_disc(0.99) WITHIN GROUP (ORDER BY took_ms),
               max(took_ms), count(*)
        FROM (
            SELECT extract(epoch FROM letters.sent_at - letters.asked_at) * 1000 AS took_ms
            FROM letters JOIN orders ON orders.id = letters.about_id
            WHERE letters.kind = 'tickets' AND letters.status = 'sent'
              AND orders.event_id = '{event}'
        ) AS mailed
    """)  # noqa: S608 - our own id
    if found[-1] == "0":
        return "      -"
    return " ".join(f"{float(value):7.0f}" for value in found[:-1]) + f"   ({found[-1]})"


def report(event: str, seen: dict[str, Any]) -> None:
    def trend(name: str) -> str:
        if name not in seen:
            return "      -"
        values = seen[name]["values"]
        return (
            f"{values['med']:7.0f} {values['p(95)']:7.0f} {values['p(99)']:7.0f}"
            f" {values['max']:7.0f}   ({values['count']:.0f})"
        )

    def count(name: str) -> int:
        return int(seen.get(name, {"values": {"count": 0}})["values"]["count"])

    print(f"\n{'':34}median    19/20  99/100     max   milliseconds")
    if "in_line" in seen:
        print(f"in the waiting room            {trend('in_line')}")
    print(f"places held                    {trend('to_hold')}")
    print(f"from the bank to a paid order  {trend('to_tickets')}")
    print(f"from there to the mail server  {until_mailed(event)}")
    print(f"every request                  {trend('http_req_duration')}")
    rate = seen["http_reqs"]["values"]["rate"]
    print(f"\nrequests a second, on average   {rate:.0f}")
    print(f"errors of the server            {count('server_errors')}")
    print(f"no answer, and sent again       {count('no_answers')}")
    print(f"told to come back in seconds    {count('told_to_come_back')}")
    print(f"told so until they gave up      {count('sent_away')}")
    for name in ("bought", "seat_gone", "sold_out", "declined", "gave_up", "refused", "broken"):
        print(f"buyers: {name:23} {count(f'buyers_{name}')}")
    print(f"buyers that never got to start  {count('dropped_iterations')}")
    rows = query(f"""
        SELECT status, count(*) FROM event_places WHERE event_id = '{event}'
        GROUP BY status ORDER BY status
    """)  # noqa: S608 - our own id
    print("places in the database         ", ", ".join(f"{count} {name}" for name, count in rows))


async def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--buyers", type=int, default=2000)
    parser.add_argument("--within", type=int, default=30, metavar="SECONDS")
    parser.add_argument("--seats", type=int, default=3000)
    parser.add_argument(
        "--waiting-room",
        type=int,
        default=0,
        metavar="HOW_MANY",
        help="let only so many choose places at a time; the others wait in line",
    )
    options = parser.parse_args()
    event = await put_on(options.seats, shoppers=options.waiting_room)
    print(
        f"{options.buyers} buyers within {options.within} s, {options.seats} seats. Event {event}"
    )
    seen = await asyncio.to_thread(
        rush,
        event,
        buyers=options.buyers,
        within_s=options.within,
        waiting_room=options.waiting_room > 0,
    )
    took_s, left = await asyncio.to_thread(drained, within_s=180)
    report(event, seen)
    print(f"letters and the rest sent after {took_s:.0f} s", f"WITHOUT {left}" if left else "")
    print(f"receipts for the tax service    {receipts_waiting()} still to go")
    print(ticketing("verify").strip())
    return 1 if left or seen["server_errors"]["values"]["count"] else 0


if __name__ == "__main__":
    demo_only()
    try:
        sys.exit(asyncio.run(main()))
    except (StandError, RefusedError, httpx.HTTPError) as error:
        sys.exit(f"FAILED: {error}")
