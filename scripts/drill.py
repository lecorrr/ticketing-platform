"""Breaks the running system in the middle of a sale, one part at a time, and measures what buyers
noticed: `make drill`, or `make drill ONLY="postgres redis"`.

Buyers arrive all the time. Each holds two places and pays, and comes back like the page does when
an answer says so or when there is none. In the end every one of them has to have tickets, and the
books have to be right."""

import argparse
import asyncio
import json
import os
import sys
import time
from collections import Counter
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from pathlib import Path
from uuid import uuid4

import httpx

from scripts.load import drained, put_on
from scripts.stand import (
    SHOP,
    SIMULATORS,
    Buyer,
    StandError,
    compose,
    demo_only,
    run,
    ticketing,
)
from simulators.organiser import RefusedError

SEATS = 2000
BUYERS_A_SECOND = 5
# How long a buyer goes on trying before they give up, which none should have to.
PATIENCE_S = 90
SETTINGS = Path(".env")


@dataclass(frozen=True)
class Failure:
    at: float
    what: str


@dataclass
class Patient(httpx.AsyncBaseTransport):
    """The network as a page uses it: what fails is asked for again."""

    failures: list[Failure] = field(default_factory=list)
    requests: int = 0
    longest_s: float = 0
    _network: httpx.AsyncHTTPTransport = field(
        default_factory=lambda: httpx.AsyncHTTPTransport(
            limits=httpx.Limits(max_connections=500, keepalive_expiry=2)
        )
    )

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        self.requests += 1
        began = time.monotonic()
        while True:
            wait_s = 1.0
            answer: httpx.Response | None = None
            try:
                answer = await self._network.handle_async_request(request)
            except httpx.TransportError as error:
                why = type(error).__name__
            else:
                if answer.status_code < 500:
                    self.longest_s = max(self.longest_s, time.monotonic() - began)
                    return answer
                why = str(answer.status_code)
                wait_s = float(answer.headers.get("retry-after", wait_s))
                await answer.aread()
                await answer.aclose()
            now = time.monotonic()
            self.failures.append(Failure(now, f"{request.method} {why}"))
            if now - began > PATIENCE_S:
                raise StandError(f"{request.method} {request.url.path}: {why} for too long")
            await asyncio.sleep(wait_s)

    async def aclose(self) -> None:
        """The clients of single buyers leave it open: it is shared by all."""

    async def hang_up(self) -> None:
        await self._network.aclose()


@dataclass
class Crowd:
    event: str
    # Two seats next to each other for each buyer, so that nobody loses one to somebody else.
    pairs: list[list[int]]
    network: Patient = field(default_factory=Patient)
    came: int = 0
    served: list[Buyer] = field(default_factory=list)
    # From the bank's yes until the order was paid.
    waited_s: list[float] = field(default_factory=list)
    lost: list[str] = field(default_factory=list)
    paid_for_nothing: list[str] = field(default_factory=list)

    @asynccontextmanager
    async def arriving(self) -> AsyncIterator[None]:
        problem: StandError | None = None
        async with asyncio.TaskGroup() as everybody:

            async def door() -> None:
                while True:
                    self.came += 1
                    everybody.create_task(self._buy(self.came))
                    await asyncio.sleep(1 / BUYERS_A_SECOND)

            opened = everybody.create_task(door())
            try:
                yield
            except StandError as error:
                # Raised in here, it would come out wrapped in a group.
                problem = error
            finally:
                opened.cancel()
        await self.network.hang_up()
        if problem:
            raise problem

    async def _buy(self, number: int) -> None:
        api = httpx.AsyncClient(
            base_url=SHOP,
            transport=self.network,
            timeout=10,
            # Limits are per address.
            headers={"x-forwarded-for": f"10.77.{number >> 8}.{number & 255}"},
        )
        buyer = Buyer(api, f"{uuid4().hex}@example.com")
        without = self.lost
        try:
            await buyer.hold(self.event, places=self.pairs[number])
            await asyncio.sleep(1)
            await buyer.pay("liqpay" if number % 3 else "monobank")
            paid_at = time.monotonic()
            without = self.paid_for_nothing
            await buyer.gets_tickets(within_s=PATIENCE_S)
            self.waited_s.append(time.monotonic() - paid_at)
            self.served.append(buyer)
        except (StandError, httpx.HTTPError) as error:
            without.append(f"buyer {number}: {error}")

    @property
    def problems(self) -> list[str]:
        return self.paid_for_nothing + self.lost


async def pairs_in(event: str) -> list[list[int]]:
    async with httpx.AsyncClient(base_url=SHOP, timeout=20) as api:
        hall = (await api.get(f"/v1/events/{event}/map")).raise_for_status().json()
    rows = [[seat[0] for seat in row["seats"]] for part in hall["sections"] for row in part["rows"]]
    return [row[at : at + 2] for row in rows for at in range(0, len(row), 2)]


def container_of(service: str) -> str:
    return compose("ps", "--quiet", service).split()[0]


async def wait_for_healthy(service: str, container: str = "") -> None:
    container = container or await asyncio.to_thread(container_of, service)
    while True:
        state = await asyncio.to_thread(
            run, "docker", "inspect", "--format", "{{json .State}}", container
        )
        seen = json.loads(state)
        if seen["Running"] and seen.get("Health", {}).get("Status") == "healthy":
            return
        await asyncio.sleep(0.2)


def killing(service: str) -> Callable[[], Awaitable[None]]:
    """The way a process dies when the kernel ends it: no warning, nothing finished, nothing
    closed. `docker kill` would not do, since Docker leaves alone what somebody has stopped."""

    async def kill() -> None:
        container = await asyncio.to_thread(container_of, service)
        pid = run("docker", "inspect", "--format", "{{.State.Pid}}", container).strip()
        run(
            *("docker", "run", "--rm", "--pid=host", "--network=none", "--user=root"),
            *("--cap-drop=ALL", "--cap-add=KILL", "postgres:18.7-alpine", "kill", "-9", pid),
        )
        await wait_for_healthy(service, container)

    return kill


async def lose_callbacks() -> None:
    async with httpx.AsyncClient(base_url=SIMULATORS) as simulators:
        as_it_was = (await simulators.get("/sim/faults")).json()
        try:
            (await simulators.put("/sim/faults", json={"lost_callbacks": 1})).raise_for_status()
            await asyncio.sleep(15)
        finally:
            (await simulators.put("/sim/faults", json=as_it_was)).raise_for_status()


async def deploy() -> None:
    """To another version and back. Without one at hand, to the same images by another name."""
    services = json.loads(compose("config", "--format", "json"))["services"]
    images = [services[name]["image"] for name in ("api", "web")]
    target = os.environ.get("TO", "")
    again = [] if target else images
    for image in again:
        run("docker", "tag", image, f"{image}-again")
    target = target or images[0].rpartition(":")[2] + "-again"
    as_it_was = await asyncio.to_thread(SETTINGS.read_text)
    for arguments in ([target], ["--back"]):
        printed = await asyncio.to_thread(run, "sh", "scripts/deploy.sh", *arguments)
        print("     ", printed.strip().splitlines()[-1])
    # The way back would lead to the names that go now.
    await asyncio.to_thread(SETTINGS.write_text, as_it_was)
    for image in again:
        run("docker", "image", "rm", f"{image}-again")


DRILLS: dict[str, tuple[str, Callable[[], Awaitable[None]]]] = {
    "deploy": ("another version, and back again", deploy),
    "api": ("one of two web processes dies", killing("api")),
    "worker": ("the worker that settles payments dies", killing("worker")),
    "relay": ("the relay dies", killing("relay")),
    "rabbitmq": ("RabbitMQ dies", killing("rabbitmq")),
    "redis": ("Redis dies", killing("redis")),
    "pgbouncer": ("PgBouncer dies", killing("pgbouncer")),
    "postgres": ("PostgreSQL dies", killing("postgres")),
    "callbacks": ("payment providers do not call back for 15 s", lose_callbacks),
}


@dataclass(frozen=True)
class Seen:
    what: str
    took_s: float
    crowd: Crowd

    def line(self) -> str:
        failures = self.crowd.network.failures
        spell_s = failures[-1].at - failures[0].at if failures else 0
        return (
            f"{self.what:44}{self.took_s:7.1f}{self.crowd.came:8}"
            f"{len(failures):9}{spell_s:9.1f}{self.crowd.network.longest_s:9.1f}"
            f"{max(self.crowd.waited_s, default=0):9.1f}{len(self.crowd.problems):7}"
        )


async def drill(name: str) -> Seen:
    what, happen = DRILLS[name]
    event = await put_on(SEATS, shoppers=0)
    crowd = Crowd(event, await pairs_in(event))
    async with crowd.arriving():
        await asyncio.sleep(4)
        started = time.monotonic()
        await happen()
        took_s = time.monotonic() - started
        await asyncio.sleep(4)
    return Seen(what, took_s, crowd)


async def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("only", nargs="*", metavar="DRILL", help=", ".join(DRILLS))
    names = parser.parse_args().only or list(DRILLS)
    if unknown := set(names) - set(DRILLS):
        parser.error(f"no such drill: {', '.join(sorted(unknown))}; there are {', '.join(DRILLS)}")
    seen = []
    for name in names:
        print(f"  ... {DRILLS[name][0]}", flush=True)
        result = await drill(name)
        failures = Counter(failure.what for failure in result.crowd.network.failures)
        for reason, times in failures.items():
            print(f"      {times} x {reason}")
        for problem in result.crowd.problems[:5]:
            print(f"      {problem}")
        seen.append(result)
    _, left = await asyncio.to_thread(drained, within_s=60)
    print(f"\n{'':44}{'took':>7}{'':8}{'failed':>9}{'over':>9}{'longest':>9}{'paid':>9}")
    print(
        f"{'':44}{'s':>7}{'buyers':>8}{'requests':>9}{'s':>9}{'wait s':>9}{'after s':>9}{'lost':>7}"
    )
    for one in seen:
        print(one.line())
    print(f"\n{ticketing('verify').strip()}", f"LEFT UNDONE: {left}" if left else "")
    return 1 if left or any(one.crowd.problems for one in seen) else 0


if __name__ == "__main__":
    demo_only()
    try:
        sys.exit(asyncio.run(main()))
    except (StandError, RefusedError, httpx.HTTPError) as error:
        sys.exit(f"FAILED: {error}")
