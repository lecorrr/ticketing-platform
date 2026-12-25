"""Counts what the program asks of the database."""

from collections.abc import Iterator
from contextlib import contextmanager

from sqlalchemy import event

from ticketing.container import Container


@contextmanager
def statements(container: Container) -> Iterator[list[str]]:
    """The statements that a container sends inside the block."""
    sent: list[str] = []
    engine = container.database.engine.sync_engine

    def note(_connection: object, _cursor: object, statement: str, *_: object) -> None:
        sent.append(statement)

    event.listen(engine, "before_cursor_execute", note)
    try:
        yield sent
    finally:
        event.remove(engine, "before_cursor_execute", note)
