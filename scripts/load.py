"""Tickets go on sale and a crowd arrives: `make load BUYERS=2000 WITHIN=30`. Prints what the crowd
saw, what the system did with it, and whether the books are right afterwards."""

import argparse
import asyncio
import json
import sys
import time
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import timedelta
from typing import Any
from uuid import uuid4

import httpx

from scripts.audience import Audience
from scripts.stand import (
    StandError,
    compose,
    deadlocks,
    demo_only,
    new_organiser,
    query,
    receipts_waiting,
    ticketing,
)
from simulators.organiser import Organiser, RefusedError


@dataclass(frozen=True)
class Crowd:
    buyers: int
    within_s: int = 30
    seats: int = 3000
    # Only so many choose places at a time, and the others wait in line. 0 is without a line.
    waiting_room: int = 0
    # So many others have the seat map open all the time.
    watching: int = 0


@dataclass(frozen=True)
class Spread:
    """In milliseconds: the middle one, 19 of 20, 99 of 100, the last, and of how many."""

    median: float
    p95: float
    p99: float
    longest: float
    count: int

    @classmethod
    def of(cls, values: Sequence[float]) -> "Spread | None":
        if not values:
            return None
        ordered = sorted(values)
        median, p95, p99, longest = (
            ordered[round((len(ordered) - 1) * part)] for part in (0.5, 0.95, 0.99, 1)
        )
        return cls(median, p95, p99, longest, len(ordered))

    def __str__(self) -> str:
        return (
            f"{self.median:7.0f} {self.p95:7.0f} {self.p99:7.0f} {self.longest:7.0f}"
            f"   ({self.count})"
        )


@dataclass(frozen=True)
class Seen:
    """What a crowd noticed, and what it left behind."""

    crowd: Crowd
    event: str
    metrics: dict[str, Any]
    # From the payment until the mail server had the tickets.
    mailed: Spread | None
    audience: Audience
    drained_after_s: float
    left: dict[str, int]
    deadlocks: int

    def count(self, name: str) -> int:
        return int(self.metrics[name]["values"]["count"]) if name in self.metrics else 0

    def spread(self, name: str) -> Spread | None:
        if not self.count(name):
            return None
        values = self.metrics[name]["values"]
        return Spread(
            values["med"], values["p(95)"], values["p(99)"], values["max"], self.count(name)
        )

    @property
    def is_broken(self) -> bool:
        return bool(self.count("server_errors") or self.left or self.deadlocks)

    @property
    def cut_off(self) -> int:
        """Buyers who were still at it two minutes after the last one had come."""
        return self.count("came") - self.count("went_home")

    @property
    def is_as_promised(self) -> bool:
        """For 99 of 100: a seat within a second, and the tickets in the mail within a minute."""
        held = self.spread("to_hold")
        return (
            not self.is_broken
            and not self.count("no_answers")
            and not self.count("sent_away")
            and not self.cut_off
            and held is not None
            and held.p99 < 1000
            and self.mailed is not None
            and self.mailed.p99 < 60_000
        )


def hall(seats: int) -> list[dict[str, Any]]:
    """Rows of forty with an aisle in the middle, forty rows to a section."""
    rows = [{"label": str(n + 1), "seats": ["1-20", "21-40"]} for n in range(seats // 40)]
    return [
        {"name": f"Сектор {number + 1}", "rows": rows[start : start + 40]}
        for number, start in enumerate(range(0, len(rows), 40))
    ]


async def offer(
    owner: Organiser, seats: int, *, shoppers: int = 0, starts_in: timedelta = timedelta(days=30)
) -> str:
    """An event in a hall of its own. With `shoppers` it has a waiting room for the others."""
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
        starts_in=starts_in,
        waiting_room=shoppers > 0,
        shoppers=max(1, shoppers),
    )


async def put_on(seats: int, *, shoppers: int = 0) -> str:
    async with new_organiser("Навантаження") as owner:
        return await offer(owner, seats, shoppers=shoppers)


async def let_in(crowd: Crowd) -> Seen:
    """Puts an event on, sells it to a crowd, and waits until everything it set off is done."""
    event = await put_on(crowd.seats, shoppers=crowd.waiting_room)
    audience = Audience(event, crowd.watching)
    before = deadlocks()
    async with audience.looking():
        metrics = await asyncio.to_thread(rush, event, crowd)
    took_s, left = await asyncio.to_thread(drained, within_s=180)
    mailed = until_mailed(event)
    return Seen(crowd, event, metrics, mailed, audience, took_s, left, deadlocks() - before)


def rush(event: str, crowd: Crowd) -> dict[str, Any]:
    settings = {
        "SHOP": "http://web:8080",
        "SIMULATORS": "http://simulators:8090",
        "EVENT": event,
        "BUYERS": str(crowd.buyers),
        "WITHIN_S": str(crowd.within_s),
        "WAITING_ROOM": "1" if crowd.waiting_room else "0",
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


def until_mailed(event: str) -> Spread | None:
    """The way we promise it to buyers: from each payment on."""
    rows = query(f"""
        SELECT extract(epoch FROM letters.sent_at - letters.asked_at) * 1000
        FROM letters JOIN orders ON orders.id = letters.about_id
        WHERE letters.kind = 'tickets' AND letters.status = 'sent' AND orders.event_id = '{event}'
    """)  # noqa: S608 - our own id
    return Spread.of([float(took_ms) for [took_ms] in rows])


def report(seen: Seen) -> None:
    def row(what: str, spread: Spread | None) -> None:
        print(f"{what:31}{spread or '      -'}")

    print(f"\n{'':34}median    19/20  99/100     max   milliseconds")
    if seen.crowd.waiting_room:
        row("in the waiting room", seen.spread("in_line"))
    row("places held", seen.spread("to_hold"))
    row("from the bank to a paid order", seen.spread("to_tickets"))
    row("from there to the mail server", seen.mailed)
    if seen.crowd.watching:
        row("seat gone on every screen", Spread.of(seen.audience.delays_ms))
    row("every request", seen.spread("http_req_duration"))
    print(f"\nrequests a second, on average   {seen.metrics['http_reqs']['values']['rate']:.0f}")
    print(f"errors of the server            {seen.count('server_errors')}")
    print(f"no answer, and sent again       {seen.count('no_answers')}")
    print(f"deadlocks in the database       {seen.deadlocks}")
    print(f"told to come back in seconds    {seen.count('told_to_come_back')}")
    print(f"told so until they gave up      {seen.count('sent_away')}")
    for name in ("bought", "seat_gone", "sold_out", "declined", "gave_up", "refused", "broken"):
        print(f"buyers: {name:23} {seen.count(f'buyers_{name}')}")
    print(f"buyers: not done after 2 min    {seen.cut_off}")
    print(f"buyers that never got to start  {seen.count('dropped_iterations')}")
    print(f"the simulated bank was silent   {seen.count('bank_silent')}")
    if seen.crowd.watching:
        print(f"pages with the map open         {seen.audience}")
    rows = query(f"""
        SELECT status, count(*) FROM event_places WHERE event_id = '{seen.event}'
        GROUP BY status ORDER BY status
    """)  # noqa: S608 - our own id
    print("places in the database         ", ", ".join(f"{count} {name}" for name, count in rows))
    without = f"WITHOUT {seen.left}" if seen.left else ""
    print(f"letters and the rest sent after {seen.drained_after_s:.0f} s", without)
    print(f"receipts for the tax service    {receipts_waiting()} still to go")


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
    parser.add_argument(
        "--watching",
        type=int,
        default=0,
        metavar="HOW_MANY",
        help="so many others have the seat map open all the time",
    )
    options = parser.parse_args()
    crowd = Crowd(
        buyers=options.buyers,
        within_s=options.within,
        seats=options.seats,
        waiting_room=options.waiting_room,
        watching=options.watching,
    )
    print(f"{crowd.buyers} buyers within {crowd.within_s} s, {crowd.seats} seats", flush=True)
    seen = await let_in(crowd)
    report(seen)
    print(ticketing("verify").strip())
    return 1 if seen.is_broken else 0


if __name__ == "__main__":
    demo_only()
    try:
        sys.exit(asyncio.run(main()))
    except (StandError, RefusedError, httpx.HTTPError) as error:
        sys.exit(f"FAILED: {error}")
