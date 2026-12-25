"""One wrong statement voids every ticket in the middle of a sale: `make accident`.

    repair   The old state is brought back beside the running database, and the rows that were
             wrecked are copied over. The sale goes on, and nobody loses anything.
    go-back  The sale is stopped and the whole database goes back to the last good second. That is
             for a disaster that left nothing to repair: every order since then is lost, and the
             payment providers are asked whose money has to be sent back.

Both do what docs/runbook.md says."""

import argparse
import asyncio
import json
import os
import sys
import time
from dataclasses import dataclass
from datetime import UTC, datetime

import httpx

from scripts.drill import Crowd, pairs_in
from scripts.load import put_on
from scripts.stand import Buyer, StandError, compose, demo_only, query, run, ticketing
from simulators.organiser import RefusedError

# Somebody looks at the screen, sees it, and types the first command.
NOTICED_AFTER_S = 3


@dataclass(frozen=True)
class Accident:
    last_good: str
    wrecked_at: str
    tickets: int


def valid_tickets() -> int:
    [[count]] = query("SELECT count(*) FROM tickets WHERE status = 'valid'")
    return int(count)


async def happen() -> Accident:
    last_good = datetime.now(tz=UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
    await asyncio.sleep(1)
    [[wrecked_at, tickets]] = query("""
        WITH wrong AS (
            UPDATE tickets SET status = 'void', voided_at = now() WHERE status = 'valid' RETURNING 1
        ) SELECT now(), count(*) FROM wrong
    """)
    print(f"{tickets} tickets are void. The last good second was {last_good}", flush=True)
    return Accident(last_good, wrecked_at, int(tickets))


async def have_a_backup() -> None:
    """A server's timer has made one long ago. A demo has none until somebody asks for it."""
    if not query("SELECT 1 FROM base_backups LIMIT 1"):
        await asyncio.to_thread(run, "sh", "scripts/backup.sh")
        print("made the first backup of this database", flush=True)


async def bring_back(moment: str) -> str:
    """Returns the volume with the database as it was."""
    printed = await asyncio.to_thread(run, "sh", "scripts/restore.sh", "--to", moment)
    return printed.split()[-1]


async def repair(accident: Accident) -> None:
    volume = await bring_back(accident.last_good)
    os.environ["RESTORED_VOLUME"] = volume
    await asyncio.to_thread(compose, "up", "--detach", "--no-deps", "--wait", "restored")
    good = compose(
        *("exec", "--no-TTY", "restored", "psql", "--username=postgres", "--dbname=ticketing"),
        "--command=COPY (SELECT id, status, voided_at FROM tickets) TO STDOUT",
    )
    # Only what the wrong statement touched. A ticket that was refunded or used since stays so.
    # Those sold between the last good second and the statement were valid.
    query(rf"""
        BEGIN;
        CREATE TEMP TABLE good (id uuid, status text, voided_at timestamptz) ON COMMIT DROP;
        COPY good FROM STDIN;
{good}\.
        UPDATE tickets SET status = coalesce(good.status, 'valid'), voided_at = good.voided_at
        FROM tickets AS wrecked LEFT JOIN good USING (id)
        WHERE tickets.id = wrecked.id AND wrecked.voided_at = '{accident.wrecked_at}';
        COMMIT;
    """)  # noqa: S608 - PostgreSQL's own output goes back into it
    compose("rm", "--stop", "--force", "restored")
    run("docker", "volume", "rm", volume)


def paid_and_unknown() -> set[str]:
    """Payments that the providers have and the database does not know."""
    printed = compose(
        *("run", "--rm", "--no-TTY", "tool", "reconcile"),
        *("--since", datetime.now(tz=UTC).date().isoformat()),
        also_fine={1},
    )
    differences = [json.loads(line) for line in printed.splitlines() if line.startswith("{")]
    return {item["provider_ref"] for item in differences if item["kind"] == "unknown_here"}


async def go_back(accident: Accident) -> None:
    await asyncio.to_thread(compose, "stop", "api")
    wrecked = json.loads(compose("config", "--format", "json"))["volumes"]["database"]["name"]
    try:
        volume = await bring_back(accident.last_good)
        await asyncio.to_thread(run, "sh", "scripts/restore.sh", "--use", volume)
    finally:
        await asyncio.to_thread(compose, "start", "api")
    # Outside a drill it is kept for a while.
    run("docker", "volume", "rm", wrecked)


async def has_lost(buyer: Buyer) -> bool:
    """The order is gone, or is there as it was before the payment began."""
    try:
        status = (await buyer.order())["status"]
        if status == "awaiting_payment":
            # The database knows of the payment, and the bank says how it ended.
            await buyer.gets_tickets(within_s=30)
            return False
        return bool(status != "paid")
    except httpx.HTTPStatusError as error:
        if error.response.status_code == httpx.codes.NOT_FOUND:
            return True
        raise


async def main() -> int:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("how", choices=["repair", "go-back"])
    how = parser.parse_args().how
    await have_a_backup()
    unknown = await asyncio.to_thread(paid_and_unknown) if how == "go-back" else set()
    event = await put_on(2000)
    crowd = Crowd(event, await pairs_in(event))
    async with crowd.arriving():
        await asyncio.sleep(8)
        accident = await happen()
        await asyncio.sleep(NOTICED_AFTER_S)
        started = time.monotonic()
        await (repair if how == "repair" else go_back)(accident)
        took_s = time.monotonic() - started
        valid = await asyncio.to_thread(valid_tickets)
        await asyncio.sleep(5)
        victims = [buyer.order_id for buyer in crowd.served if await has_lost(buyer)]

    print(f"it took {took_s:.0f} s; {crowd.came} buyers came in all")
    print(f"nobody could buy for {crowd.network.longest_s:.1f} s")
    print(f"valid tickets: {accident.tickets} then, {valid} now, with those sold since")
    print(f"had chosen places and have to choose again: {len(crowd.lost)}")
    paid_in_vain = len(victims) + len(crowd.paid_for_nothing)
    print(f"had paid, and the shop does not know it any more: {paid_in_vain}")
    if how == "go-back":
        named = await asyncio.to_thread(paid_and_unknown) - unknown
        print(f"payments that the providers name for sending back: {len(named)}")
        paid_in_vain -= len(named)
    print(ticketing("verify").strip())
    if valid < accident.tickets or paid_in_vain:
        raise StandError("not everything is back or accounted for")
    return 0


if __name__ == "__main__":
    demo_only()
    try:
        sys.exit(asyncio.run(main()))
    except (StandError, RefusedError, httpx.HTTPError) as error:
        sys.exit(f"FAILED: {error}")
