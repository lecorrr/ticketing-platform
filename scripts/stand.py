"""The running system as somebody outside sees it: buyers and organisers through the shop's
address, their banks through the simulators, letters through Mailpit. What only the operator can do
goes through `docker compose`, the way the operator would do it."""

import asyncio
import json
import os
import subprocess
import sys
import time
from collections.abc import AsyncIterator, Awaitable, Callable, Container
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from typing import Any
from uuid import uuid4

import httpx

from simulators.organiser import Organiser

SHOP = os.environ.get("SHOP", "http://localhost:8080")
SIMULATORS = os.environ.get("SIMULATORS", "http://localhost:8090")
MAILPIT = os.environ.get("MAILPIT", "http://localhost:8025")
# How long a buyer goes on trying before they give up, which none should have to.
PATIENCE_S = 90


class StandError(Exception):
    """The running system did not do what it should have."""


def run(*command: str, stdin: str | None = None, also_fine: Container[int] = ()) -> str:
    """Returns what a command printed. It has to end with 0, or with one of the codes that are
    `also_fine`."""
    done = subprocess.run(
        command, input=stdin, capture_output=True, text=True, check=False, timeout=300
    )
    if done.returncode and done.returncode not in also_fine:
        raise StandError(f"{' '.join(command)}: {done.stdout}{done.stderr}")
    return done.stdout


def compose(*arguments: str, stdin: str | None = None, also_fine: Container[int] = ()) -> str:
    return run("docker", "compose", *arguments, stdin=stdin, also_fine=also_fine)


def ticketing(*arguments: str) -> str:
    return compose("run", "--rm", "--no-TTY", "tool", *arguments)


def demo_only() -> None:
    """These scripts sell thousands of seats, stop services and ruin data. Asks the system itself
    and not a file beside it, which may belong to another one."""
    settings = json.loads(compose("config", "--format", "json"))["services"]
    environment = settings["api"]["environment"]["TICKETING_ENVIRONMENT"]
    if environment != "demo" or "simulators" not in settings:
        sys.exit(f"This is only for a demo. TICKETING_ENVIRONMENT here is {environment!r}.")


def query(statement: str) -> list[list[str]]:
    """Asks PostgreSQL as its superuser, so row-level security hides nothing."""
    answer = compose(
        *("exec", "--no-TTY", "postgres", "psql", "--username=postgres", "--dbname=ticketing"),
        *("--no-align", "--tuples-only", "--quiet", "--set=ON_ERROR_STOP=1"),
        stdin=statement,
    )
    return [line.split("|") for line in answer.splitlines() if line]


def receipts_waiting() -> int:
    [[count]] = query("""
        SELECT count(*) FROM fiscal_receipts WHERE status NOT IN ('done', 'failed')
    """)
    return int(count)


def deadlocks() -> int:
    """Since the database was made. Each cost somebody a second, and one of two their work."""
    [[count]] = query("SELECT deadlocks FROM pg_stat_database WHERE datname = 'ticketing'")
    return int(count)


async def eventually[Found](
    what: str, look: Callable[[], Awaitable[Found | None]], *, within_s: float = 20
) -> Found:
    """Asks again until there is an answer. The work behind it is done by other processes."""
    clock = asyncio.get_running_loop()
    end = clock.time() + within_s
    while clock.time() < end:
        if found := await look():
            return found
        await asyncio.sleep(0.1)
    raise StandError(f"{what}: not within {within_s:.0f} seconds")


@asynccontextmanager
async def new_organiser(name: str) -> AsyncIterator[Organiser]:
    """With an address of their own, because the shop limits how many accept an invitation from
    one, and the scripts bring a new organiser for every crowd."""
    number = uuid4().bytes
    address = {"x-forwarded-for": f"10.88.{number[0]}.{number[1]}"}
    email = f"owner-{uuid4().hex[:12]}@example.com"
    who = ("--name", name, "--owner-email", email, "--owner-name", name)
    printed = await asyncio.to_thread(ticketing, "create-organiser", *who)
    async with httpx.AsyncClient(base_url=SHOP, headers=address, timeout=60) as api:
        yield await Organiser.enrol(
            api, invitation=printed.split()[-1], email=email, password=f"a long one {uuid4().hex}"
        )


@dataclass
class Buyer:
    api: httpx.AsyncClient
    email: str
    order_id: str = ""
    token: str = ""

    async def hold(self, event_id: str, **wish: Any) -> None:
        """Takes places, by number or as many as wished for in a zone."""
        answer = await self.api.post(
            f"/v1/events/{event_id}/orders",
            json={"email": self.email, "name": "Леся Українка", **wish},
            headers={"idempotency-key": str(uuid4())},
        )
        answer.raise_for_status()
        self.order_id, self.token = answer.json()["id"], answer.json()["token"]

    async def pay(self, provider: str, outcome: str = "success") -> None:
        """Presses the button on the simulated provider's page."""
        answer = await self.api.post(
            f"/v1/orders/{self.order_id}/payments",
            json={"provider": provider},
            headers=self._headers,
        )
        answer.raise_for_status()
        form = answer.json()
        if provider == "liqpay":
            page = form["fields"] | {"outcome": outcome}
            pressed = await self.api.post(f"{SIMULATORS}/sim/liqpay/pay", data=page)
        else:
            invoice = form["url"].rpartition("/")[2]
            pressed = await self.api.post(
                f"{SIMULATORS}/sim/monobank/{invoice}/pay", data={"outcome": outcome}
            )
        if pressed.is_error:
            raise StandError(f"{provider}'s simulator: {pressed.status_code} {pressed.text}")

    async def order(self) -> dict[str, Any]:
        answer = await self.api.get(f"/v1/orders/{self.order_id}", headers=self._headers)
        answer.raise_for_status()
        found: dict[str, Any] = answer.json()
        return found

    async def reaches(self, status: str) -> dict[str, Any]:
        async def look() -> dict[str, Any] | None:
            order = await self.order()
            return order if order["status"] == status else None

        return await eventually(f"the order becomes {status}", look)

    async def gets_tickets(self, *, within_s: float) -> None:
        """Waits the way the page does. After three seconds without news it says so."""
        end = time.monotonic() + within_s
        seconds = 0
        while (await self.order())["status"] != "paid":
            if time.monotonic() > end:
                raise StandError(f"paid, and no tickets within {within_s:.0f} seconds")
            seconds += 1
            if seconds % 10 == 3:
                back = f"/v1/orders/{self.order_id}/payments/returned"
                (await self.api.post(back, headers=self._headers)).raise_for_status()
            await asyncio.sleep(1)

    async def tickets(self) -> bytes:
        answer = await self.api.get(
            f"/v1/orders/{self.order_id}/tickets.pdf", headers=self._headers
        )
        answer.raise_for_status()
        return answer.content

    @property
    def _headers(self) -> dict[str, str]:
        return {"x-order-token": self.token}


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


async def rows_of(api: httpx.AsyncClient, event: str) -> list[list[int]]:
    """The seats of the hall by their numbers, row by row from the stage."""
    hall = (await api.get(f"/v1/events/{event}/map")).raise_for_status().json()
    return [[seat[0] for seat in row["seats"]] for part in hall["sections"] for row in part["rows"]]


async def letters_to(outside: httpx.AsyncClient, email: str) -> list[dict[str, Any]]:
    found = await outside.get(f"{MAILPIT}/api/v1/search", params={"query": f'to:"{email}"'})
    found.raise_for_status()
    letters: list[dict[str, Any]] = found.json()["messages"]
    return letters
