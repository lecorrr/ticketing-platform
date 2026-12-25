"""The `ticketing` command. It reads arguments and prints; commands.py does the work."""

import argparse
import sys
from collections.abc import Callable, Sequence
from datetime import UTC, date, datetime, time, timedelta
from uuid import UUID

from ticketing import __version__, commands
from ticketing.core.errors import TicketingError


def main(arguments: Sequence[str] | None = None) -> int:
    options = _parser().parse_args(arguments)
    try:
        result: int = options.run(options)
    except TicketingError as error:
        print(f"ticketing: {error}", file=sys.stderr)
        return 2
    return result


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="ticketing", description="Sells event tickets.")
    parser.add_argument("--version", action="version", version=f"ticketing {__version__}")
    known = parser.add_subparsers(required=True, metavar="command")

    def add(
        name: str, run: Callable[[argparse.Namespace], int], about: str
    ) -> argparse.ArgumentParser:
        command = known.add_parser(name, help=about, description=about)
        command.set_defaults(run=run)
        return command

    serve = add("serve", _serve, "answer HTTP requests")
    serve.add_argument("--host", default="127.0.0.1")
    serve.add_argument("--port", type=_port, default=8000)
    worker = add("worker", _worker, "do background work")
    worker.add_argument("--queues", default="", help="names with commas; all by default")
    worker.add_argument("--concurrency", type=_positive, default=4)
    scheduler = add("scheduler", _scheduler, "start recurring work; run exactly one")
    scheduler.add_argument("--state", default="celerybeat-schedule", help="a file it writes")
    add("relay", _relay, "hand messages from the database to RabbitMQ")
    migrate = add("migrate", _migrate, "bring the database schema up to date")
    migrate.add_argument("--to", default="head", help="a revision; the newest by default")
    health = add("health", _health, "exit with 0 if a process answers; for container checks")
    health.add_argument("url")
    add("doctor", _doctor, "check the settings and everything the program connects to")
    organiser = add("create-organiser", _create_organiser, "add an organiser and invite its owner")
    organiser.add_argument("--name", required=True)
    organiser.add_argument("--fee-percent", type=_percent, default=5.0)
    organiser.add_argument("--owner-email", required=True)
    organiser.add_argument("--owner-name", required=True)
    reset = add("reset-access", _reset_access, "a new invitation for somebody locked out")
    reset.add_argument("--email", required=True)
    add("verify", _verify, "check that no seat is sold twice and that all money is accounted for")
    reconcile = add("reconcile", _reconcile, "compare payments with the providers' own lists")
    yesterday = datetime.now(tz=UTC).date() - timedelta(days=1)
    reconcile.add_argument("--since", type=date.fromisoformat, default=yesterday)
    reconcile.add_argument("--days", type=_positive, default=1)
    dead = add("dead-letters", _dead_letters, "show messages that killed every worker")
    dead.add_argument("--drop", action="store_true", help="and delete those that are shown")
    add("partitions", _partitions, "make partitions for the days to come and drop old ones")
    receipts = add("retry-receipts", _retry_receipts, "send refused fiscal receipts again")
    receipts.add_argument("--organiser", type=UUID, required=True)
    return parser


def _positive(text: str) -> int:
    value = int(text)
    if value < 1:
        raise argparse.ArgumentTypeError("has to be at least 1")
    return value


def _port(text: str) -> int:
    value = int(text)
    if not 0 < value < 65536:
        raise argparse.ArgumentTypeError("has to be between 1 and 65535")
    return value


def _percent(text: str) -> float:
    value = float(text)
    if not 0 <= value <= 30:
        raise argparse.ArgumentTypeError("has to be between 0 and 30")
    return value


def _serve(options: argparse.Namespace) -> int:
    commands.serve(host=options.host, port=options.port)
    return 0


def _worker(options: argparse.Namespace) -> int:
    names = [name.strip() for name in options.queues.split(",") if name.strip()]
    commands.work(queues=names, concurrency=options.concurrency)
    return 0


def _scheduler(options: argparse.Namespace) -> int:
    commands.schedule(state=options.state)
    return 0


def _relay(_: argparse.Namespace) -> int:
    commands.relay()
    return 0


def _migrate(options: argparse.Namespace) -> int:
    commands.migrate(revision=options.to)
    return 0


def _health(options: argparse.Namespace) -> int:
    return 0 if commands.health(url=options.url) else 1


def _doctor(_: argparse.Namespace) -> int:
    findings = commands.doctor()
    for name, good, found in findings:
        print(f"{'ok  ' if good else 'FAIL'}  {name:<18} {found}")
    return 0 if all(good for _, good, _ in findings) else 1


def _create_organiser(options: argparse.Namespace) -> int:
    organiser_id, link = commands.create_organiser(
        name=options.name,
        fee_percent=options.fee_percent,
        email=options.owner_email,
        owner=options.owner_name,
    )
    print(f"organiser  {organiser_id}\ninvitation {link}")
    return 0


def _reset_access(options: argparse.Namespace) -> int:
    print(f"invitation {commands.reset_access(email=options.email)}")
    return 0


def _verify(_: argparse.Namespace) -> int:
    looked_at, broken = commands.verify()
    for line in broken:
        print(line)
    print(f"{looked_at} organisers looked at, {len(broken)} rules broken")
    return 1 if broken else 0


def _reconcile(options: argparse.Namespace) -> int:
    since = datetime.combine(options.since, time.min, tzinfo=UTC)
    differences = commands.reconcile(since=since, until=since + timedelta(days=options.days))
    for line in differences:
        print(line)
    print(f"{len(differences)} differences")
    return 1 if differences else 0


def _dead_letters(options: argparse.Namespace) -> int:
    letters = commands.dead_letters(drop=options.drop)
    for line in letters:
        print(line)
    print(f"{len(letters)} dead letters{', now deleted' if letters and options.drop else ''}")
    return 0


def _partitions(_: argparse.Namespace) -> int:
    for change, partition in commands.keep_partitions():
        print(f"{change} {partition}")
    return 0


def _retry_receipts(options: argparse.Namespace) -> int:
    print(f"{commands.retry_receipts(organiser_id=options.organiser)} receipts will be sent again")
    return 0


if __name__ == "__main__":
    sys.exit(main())
