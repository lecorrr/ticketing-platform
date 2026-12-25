"""The `ticketing` command. It reads arguments and prints; commands.py does the work."""

import argparse
import sys
from collections.abc import Callable, Sequence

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
    migrate = add("migrate", _migrate, "bring the database schema up to date")
    migrate.add_argument("--to", default="head", help="a revision; the newest by default")
    health = add("health", _health, "exit with 0 if a process answers; for container checks")
    health.add_argument("url")
    return parser


def _port(text: str) -> int:
    value = int(text)
    if not 0 < value < 65536:
        raise argparse.ArgumentTypeError("has to be between 1 and 65535")
    return value


def _serve(options: argparse.Namespace) -> int:
    commands.serve(host=options.host, port=options.port)
    return 0


def _migrate(options: argparse.Namespace) -> int:
    commands.migrate(revision=options.to)
    return 0


def _health(options: argparse.Namespace) -> int:
    return 0 if commands.health(url=options.url) else 1


if __name__ == "__main__":
    sys.exit(main())
