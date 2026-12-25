"""One crowd after another, to find out what this machine can take and what happens beyond that:
`make stress`, or `make stress STEADY=60` to sell for an hour at the end and not for five minutes.

The README promises 99 of 100 buyers a seat within a second and the tickets in the mail within a
minute. A crowd that is too large waits longer. What it may never see is an error, and what it may
never leave behind is a broken rule, work that is not done, or a container that had to restart."""

import argparse
import asyncio
import os
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path

import httpx

from scripts.load import Crowd, Seen, Spread, let_in
from scripts.stand import StandError, compose, demo_only, run, ticketing
from simulators.organiser import RefusedError

USUAL = 600
# The crowd has to fit into this machine as well, and k6 takes this much for each buyer.
A_BUYER_KB = 1600
# Here each web process has two of the processor's threads to itself and to what it asks for.
THREADS_FOR_TWICE_THE_PROCESSES = 8


def of(buyers: int) -> Crowd:
    """With seats for everybody, so that all of them go to the bank."""
    return Crowd(buyers, seats=min(20_000, max(3000, 5 * buyers)))


def most_buyers() -> int:
    """That half of the free memory has room for."""
    with Path("/proc/meminfo").open() as file:
        [free_kb] = [int(line.split()[1]) for line in file if line.startswith("MemAvailable:")]
    return min(10_000, free_kb // 2 // A_BUYER_KB)


@dataclass
class Stress:
    most: int = field(default_factory=most_buyers)
    problems: list[str] = field(default_factory=list)

    async def crowd(self, what: str, crowd: Crowd, *, has_to_be_quick: bool = False) -> Seen:
        seen = await let_in(crowd)
        self.look_at(what, seen, has_to_be_quick=has_to_be_quick)
        if gone := Spread.of(seen.audience.delays_ms):
            print(
                f"    a seat was gone from every screen after {gone.median / 1000:.1f} s, "
                f"99 of 100 times within {gone.p99 / 1000:.1f}\n    looking on: {seen.audience}",
                flush=True,
            )
        return seen

    def look_at(self, what: str, seen: Seen, *, has_to_be_quick: bool) -> None:
        held, mailed = seen.spread("to_hold"), seen.mailed
        if held is None or mailed is None:
            raise StandError(f"{what}: nobody bought anything, so nothing was measured")
        word = "BROKEN" if seen.is_broken else "" if seen.is_as_promised else "slower"
        print(
            f"{what:44}{held.median / 1000:7.2f}{held.p99 / 1000:7.2f}"
            f"{mailed.median / 1000:7.0f}{mailed.p99 / 1000:6.0f}"
            f"{seen.count('told_to_come_back'):8}{seen.count('server_errors'):8}  {word}".rstrip(),
            flush=True,
        )
        if lost := seen.count("no_answers"):
            print(f"    {lost} requests had no answer and were sent again, as the page does it")
        if gave_up := seen.count("sent_away"):
            print(f"    {gave_up} times somebody gave up, after being told so over and over again")
        if seen.cut_off:
            print(f"    {seen.cut_off} were not done two minutes after the last one had come")
        if seen.is_broken:
            self.problems.append(
                f"{what}: {seen.count('server_errors')} errors, {seen.deadlocks} deadlocks, "
                f"left undone: {seen.left or 'nothing'}"
            )
        elif has_to_be_quick and not seen.is_as_promised:
            self.problems.append(f"{what}: slower than the README promises")
        if seen.audience.streams_lost:
            self.problems.append(f"{what}: {seen.audience.streams_lost} live maps broke off")

    async def climb(self, buyers: int) -> int:
        """Returns the first crowd that has to wait longer than promised."""
        while buyers <= self.most:
            seen = await self.crowd(f"{buyers:,} buyers in 30 s", of(buyers))
            if not seen.is_as_promised:
                return buyers
            buyers = buyers * 3 // 2
        print(f"    and there is no memory for a crowd of {buyers:,}")
        return buyers

    async def sell_for(self, minutes: int, buyers: int) -> None:
        """What grows a little with each sale shows only here."""
        end = time.monotonic() + 60 * minutes
        rounds: list[Seen] = []
        first: dict[str, float] = {}
        while time.monotonic() < end:
            rounds.append(await let_in(Crowd(buyers, within_s=60)))
            first = first or memory()
            if rounds[-1].is_broken:
                break
        worst = max(rounds, key=lambda seen: (seen.is_broken, _slowness(seen)))
        what = f"{buyers:,} a minute, slowest of {len(rounds)}"
        self.look_at(what, worst, has_to_be_quick=True)
        last = memory()
        most = sorted(last, key=lambda name: last[name], reverse=True)[:4]
        print(
            "    of its memory limit, after the first and after the last: "
            + ", ".join(f"{name} {first.get(name, 0):.0f}-{last[name]:.0f}%" for name in most),
            flush=True,
        )


def _slowness(seen: Seen) -> float:
    held = seen.spread("to_hold")
    return held.p99 if held else 0


def memory() -> dict[str, float]:
    """How much of its limit each container uses, in percent."""
    printed = run(
        *("docker", "stats", "--no-stream", "--format", "{{.Name}} {{.MemPerc}}"),
        *compose("ps", "--quiet").split(),
    )
    rows = (line.split() for line in printed.splitlines())
    return {name.removeprefix("ticketing-"): float(part.rstrip("%")) for name, part in rows}


def restarts() -> dict[str, int]:
    """Docker starts a container again when its program ends, or is ended for lack of memory."""
    printed = run(
        *("docker", "inspect", "--format", "{{.Name}} {{.RestartCount}}"),
        *compose("ps", "--quiet").split(),
    )
    rows = (line.split() for line in printed.splitlines())
    return {name.removeprefix("/ticketing-"): int(count) for name, count in rows}


def web_processes(how_many: int) -> None:
    scale = ("--no-recreate", "--no-build", "--scale", f"api={how_many}")
    compose("up", "--detach", "--wait", *scale)


async def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--steady", type=int, default=5, metavar="MINUTES")
    minutes = parser.parse_args().steady
    stress, before = Stress(), restarts()
    print(f"{os.cpu_count()} threads, two web processes\n")
    print(f"{'':44}{'seat after s':>14}{'tickets s':>13}{'come':>8}")
    print(f"{'':44}{'median':>7}{'99%':>7}{'median':>7}{'99%':>6}{'back':>8}{'errors':>8}")
    for _ in range(3):
        await stress.crowd("the usual 600 buyers in 30 s", of(USUAL), has_to_be_quick=True)
    too_many = await stress.climb(USUAL * 3 // 2)
    far_too_many = min(2 * too_many, stress.most)
    await stress.crowd(f"far too many: {far_too_many:,} in 30 s", of(far_too_many))
    await stress.crowd("2,000 buyers in 10 s for 200 seats", Crowd(2000, 10, seats=200))
    line = Crowd(3000, waiting_room=75)
    await stress.crowd("3,000 buyers, 75 of them at a time", line)
    looked_at = Crowd(USUAL, watching=3000)
    await stress.crowd("600 buyers while 3,000 look on", looked_at, has_to_be_quick=True)
    if (os.cpu_count() or 1) >= THREADS_FOR_TWICE_THE_PROCESSES and too_many <= stress.most:
        print("with four web processes")
        web_processes(4)
        await stress.climb(too_many)
        web_processes(2)
    if minutes:
        await stress.sell_for(minutes, USUAL)
    await stress.crowd("the usual 600 once more", of(USUAL), has_to_be_quick=True)
    again = [name for name, count in restarts().items() if count > before.get(name, 0)]
    if again:
        stress.problems.append(f"restarted by Docker: {', '.join(again)}")
    print(f"\n{ticketing('verify').strip()}, {ticketing('dead-letters').strip()}")
    for problem in stress.problems:
        print(f"NOT AS INTENDED: {problem}")
    return 1 if stress.problems else 0


if __name__ == "__main__":
    demo_only()
    try:
        sys.exit(asyncio.run(main()))
    except (StandError, RefusedError, httpx.HTTPError) as error:
        sys.exit(f"FAILED: {error}")
