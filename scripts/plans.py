"""What the program's queries cost when there is a lot to look through: `make plans`.

Fills a scratch database in the test PostgreSQL with 280,000 orders (perf/fill.sql), asks the
program what visitors, organisers and the sweeps ask it all day long, and lets PostgreSQL say how
it found each answer. PostgreSQL does that with auto_explain and not EXPLAIN, which would not show
what happens inside the lookup functions."""

import argparse
import asyncio
import json
import logging
import os
import sys
import time
from collections.abc import Awaitable, Callable, Iterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import asyncpg
import httpx
from sqlalchemy import event

from tests.support.settings import make_settings
from tests.support.simulators import Providers
from ticketing.api.app import create_app
from ticketing.container import Container
from ticketing.core.access import Principal, Role
from ticketing.db.migrations import upgrade
from ticketing.db.outbox import Message
from ticketing.jobs.relay import Relay

DATABASE = "ticketing_plans"
FILL = Path(__file__).parent.parent / "perf" / "fill.sql"
SERVER = os.environ.get("TEST_POSTGRES", "127.0.0.1:55432")
_EXPLAINED = """
    ALTER DATABASE ticketing_plans SET session_preload_libraries = 'auto_explain';
    ALTER DATABASE ticketing_plans SET auto_explain.log_min_duration = 0;
    ALTER DATABASE ticketing_plans SET auto_explain.log_analyze = on;
    ALTER DATABASE ticketing_plans SET auto_explain.log_buffers = on;
    ALTER DATABASE ticketing_plans SET auto_explain.log_nested_statements = on;
    ALTER DATABASE ticketing_plans SET auto_explain.log_format = json;
    ALTER DATABASE ticketing_plans SET auto_explain.log_level = notice;
"""


@dataclass(frozen=True)
class Scan:
    """One step of a plan that reads a table."""

    table: str
    how: str
    found: float
    thrown_away: float


@dataclass(frozen=True)
class Statement:
    sql: str
    took_ms: float
    pages: int
    scans: list[Scan]
    plan: dict[str, Any]

    @classmethod
    def read(cls, message: str) -> "Statement":
        took, _, content = message.partition("plan:\n")
        explained = json.loads(content)
        plan = explained["Plan"]
        return cls(
            sql=" ".join(explained["Query Text"].split()),
            took_ms=float(took.split()[1]),
            pages=plan.get("Shared Hit Blocks", 0) + plan.get("Shared Read Blocks", 0),
            scans=list(_scans(plan)),
            plan=explained,
        )


def _scans(node: dict[str, Any]) -> Iterator[Scan]:
    if "Relation Name" in node and "Scan" in node["Node Type"]:
        loops = node["Actual Loops"]
        removed = node.get("Rows Removed by Filter", 0) + node.get(
            "Rows Removed by Index Recheck", 0
        )
        yield Scan(
            node["Relation Name"], node["Node Type"], node["Actual Rows"] * loops, removed * loops
        )
    for child in node.get("Plans", ()):
        yield from _scans(child)


@dataclass
class Asked:
    what: str
    took_ms: float
    statements: list[Statement] = field(default_factory=list)

    @property
    def own(self) -> list[Statement]:
        """A lookup function is noted twice: the call, and what it does inside."""
        return [one for one in self.statements if "lookup." not in one.sql]

    @property
    def pages(self) -> int:
        return sum(one.pages for one in self.own)

    @property
    def worst(self) -> Scan | None:
        scans = [scan for one in self.own for scan in one.scans]
        return max(scans, key=lambda scan: scan.thrown_away, default=None)


class Watched:
    """The program with somebody writing down every statement it sends."""

    def __init__(self, role: str) -> None:
        settings = make_settings(role)
        address = f"postgresql://{role}:test@{SERVER}/{DATABASE}"
        self.program = Container(
            settings.model_copy(update={"database_url": address}), transport=Providers().transport
        )
        self._heard: list[str] = []
        event.listen(self.program.database.engine.sync_engine, "connect", self._listen)

    def _listen(self, connection: Any, _: object) -> None:
        connection.driver_connection.add_log_listener(
            lambda _, message: self._heard.append(message.message)
        )

    async def ask(self, what: str, work: Callable[[], Awaitable[object]]) -> Asked:
        """Twice, and the second time counts: by then its pages are in memory, as they would be
        on a server that has been up for more than a minute."""
        for _ in range(2):
            self._heard.clear()
            started = time.perf_counter()
            await work()
            took_ms = (time.perf_counter() - started) * 1000
        plans = [heard for heard in self._heard if heard.startswith("duration:")]
        return Asked(what, took_ms, [Statement.read(plan) for plan in plans])


async def prepare(*, fresh: bool, revision: str) -> None:
    server = await asyncpg.connect(f"postgresql://postgres:test@{SERVER}/postgres")
    there = await server.fetchval("SELECT 1 FROM pg_database WHERE datname = $1", DATABASE)
    if fresh or not there:
        await server.execute(f"DROP DATABASE IF EXISTS {DATABASE} WITH (FORCE)")
        await server.execute(f"CREATE DATABASE {DATABASE} OWNER ticketing_owner")
        await _migrate(revision)
        filling = await asyncpg.connect(f"postgresql://postgres:test@{SERVER}/{DATABASE}")
        started = time.monotonic()
        # One at a time: VACUUM refuses to be in a transaction, which a script is.
        for statement in FILL.read_text().rstrip().removesuffix(";").split(";\n"):
            await filling.execute(statement, timeout=300)
        count = await filling.fetchval("SELECT count(*) FROM orders")
        await filling.close()
        print(f"{count} orders made in {time.monotonic() - started:.0f} s")
        await _check()
        await server.execute(_EXPLAINED)
    else:
        await _migrate(revision)
    await server.close()


async def _check() -> None:
    """Plans for made-up rows say something only if the rows are like real ones."""
    watched = Watched("ticketing_worker")
    started = time.monotonic()
    organisers, broken = await watched.program.reports.verify()
    await watched.program.close()
    if broken:
        raise SystemExit(f"perf/fill.sql breaks the program's own rules: {broken[0]}")
    print(f"`verify` read all of it in {time.monotonic() - started:.0f} s, {organisers} organisers")


async def _migrate(revision: str) -> None:
    owner = f"postgresql://ticketing_owner:test@{SERVER}/{DATABASE}"
    await asyncio.to_thread(upgrade, owner, revision)


@dataclass(frozen=True)
class Known:
    """What is asked for: an event on sale of the largest organiser, and one that is long over."""

    organiser: UUID
    on_sale: UUID
    over: UUID
    order: UUID
    number: str
    email: str


async def _look_around() -> Known:
    superuser = await asyncpg.connect(f"postgresql://postgres:test@{SERVER}/{DATABASE}")
    organiser = await superuser.fetchval("""
        SELECT organiser_id FROM orders GROUP BY 1 ORDER BY count(*) DESC LIMIT 1
    """)
    nearest = """
        SELECT id FROM events WHERE organiser_id = $1 AND (starts_at > now()) = $2
        ORDER BY abs(extract(epoch FROM starts_at - now())) LIMIT 1
    """
    on_sale = await superuser.fetchval(nearest, organiser, True)
    over = await superuser.fetchval(nearest, organiser, False)
    order = await superuser.fetchrow(
        "SELECT id, number, email FROM orders WHERE event_id = $1 LIMIT 1", over
    )
    await superuser.close()
    return Known(organiser, on_sale, over, order["id"], order["number"], order["email"])


async def visitors_and_staff(known: Known) -> list[Asked]:
    watched = Watched("ticketing_api")
    web = watched.program
    who = Principal(uuid4(), known.organiser, uuid4(), Role.OWNER, fresh_until=None)
    staff = {"authorization": f"Bearer {web.access_tokens.issue(who, now=web.clock())}"}
    buyer = {"x-order-token": web.order_tokens.issue(known.order)}
    transport = httpx.ASGITransport(app=create_app(lambda: web))
    asked = []
    async with httpx.AsyncClient(transport=transport, base_url="http://plans") as api:

        async def ask(what: str, method: str, path: str, **options: Any) -> None:
            async def request() -> None:
                # Nothing from the second before: this is about the database.
                web.__dict__.pop("catalogue", None)
                answer = await api.request(method, path, **options)
                answer.raise_for_status()

            asked.append(await watched.ask(what, request))

        event, over = f"/v1/events/{known.on_sale}", f"/v1/organiser/events/{known.over}"
        await ask("the front page", "GET", "/v1/events")
        await ask("the front page, one city", "GET", "/v1/events", params={"city": "Львів"})
        await ask("an event", "GET", event)
        await ask("its seat map", "GET", f"{event}/map")
        await ask("what is free", "GET", f"{event}/availability")
        await ask("a buyer's own order", "GET", f"/v1/orders/{known.order}", headers=buyer)
        await ask("events of an organiser", "GET", "/v1/organiser/events", headers=staff)
        await ask("orders of an event", "GET", f"{over}/orders", headers=staff)
        await ask("report of an event", "GET", f"{over}/report", headers=staff)
        number = f"/v1/organiser/orders/by-number/{known.number}"
        await ask("an order by its number", "GET", number, headers=staff)
        search = {"email": known.email}
        path = "/v1/organiser/orders/search"
        await ask("orders by e-mail", "POST", path, json=search, headers=staff)
        await ask("list for the door", "GET", f"/v1/door/events/{known.over}", headers=staff)
    await web.close()
    return asked


async def background() -> list[Asked]:
    watched = Watched("ticketing_worker")
    do = watched.program

    def nowhere(_: Message) -> None:
        raise AssertionError("there is no message to hand over")

    relay = Relay(database=do.database, publish=nowhere, metrics=do.metrics, clock=do.clock)
    asked = [
        await watched.ask("holds that ran out", do.orders.expire_due),
        await watched.ask("payments to ask about", do.payments.check_due),
        await watched.ask("refunds to send", do.refunds.send_due),
        await watched.ask("letters to send", do.letters.send_due),
        await watched.ask("messages to hand over", relay.hand_over),
        await watched.ask("how much waits", relay.look),
        await watched.ask("what is overdue", do.upkeep.look_for_overdue),
    ]
    await do.close()
    return asked


def show(asked: list[Asked]) -> None:
    print(f"\n{'':26}{'ms':>8}{'statements':>12}{'pages':>9}   most rows read for nothing")
    for one in asked:
        worst = one.worst
        nothing = ""
        if worst is not None and worst.thrown_away >= 1000:
            nothing = f"{worst.thrown_away:,.0f} of {worst.table}, {worst.how}"
        print(
            f"{one.what:26}{one.took_ms:8.1f}{len(one.own):12}{one.pages:9,}   {nothing}".rstrip()
        )


async def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--at", metavar="REVISION", help="with the schema as it was then")
    parser.add_argument("--fresh", action="store_true", help="make the database again")
    parser.add_argument("--show", metavar="WHAT", help="whole plans, for example 'the front page'")
    options = parser.parse_args()
    logging.disable()
    await prepare(fresh=options.fresh or options.at is not None, revision=options.at or "head")
    known = await _look_around()
    asked = await visitors_and_staff(known) + await background()
    show(asked)
    for one in asked:
        if one.what == options.show:
            for statement in one.own:
                print(f"\n{statement.took_ms} ms\n{json.dumps(statement.plan, indent=2)}")


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
