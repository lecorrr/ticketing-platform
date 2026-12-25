"""What the program does without being asked: every job runs, old things go, and work that stays
undone is counted."""

from collections.abc import AsyncIterator
from datetime import timedelta

import pytest

from tests.support.clock import Clock
from ticketing.container import Container
from ticketing.db.outbox import Topic, announce


@pytest.fixture
async def _partitions_as_before(worker: Container, clock: Clock) -> AsyncIterator[None]:
    yield
    clock.reset()
    await worker.upkeep.keep_partitions()


@pytest.mark.usefixtures("_partitions_as_before")
async def test_partitions_are_made_ahead_and_dropped_when_nothing_waits_in_them(
    worker: Container, clock: Clock
) -> None:
    await worker.upkeep.keep_partitions()
    assert await worker.upkeep.keep_partitions() == [], "a second look finds nothing to do"
    async with worker.database.as_nobody() as session:
        await announce(session, Topic.HANDLE_CALLBACKS)

    def day(days: int) -> str:
        return f"outbox_{clock() + timedelta(days=days):%Y%m%d}"

    today, tomorrow, far = day(0), day(1), day(24)
    clock.forward(days=10)
    changes = {name: change for change, name in await worker.upkeep.keep_partitions()}
    assert changes[far] == "created"
    assert changes[tomorrow] == "dropped"
    assert changes[today] == "kept, not handed over"
