"""What the program does without being asked: every job runs, old things go, and work that stays
undone is counted."""

import asyncio
import inspect
from collections.abc import AsyncIterator
from datetime import timedelta
from uuid import UUID, uuid4

import asyncpg
import pytest

from tests.support.clock import Clock
from tests.support.people import Organiser
from tests.support.sales import Shop
from tests.support.shows import put_on
from ticketing.container import Container
from ticketing.db.outbox import Topic, announce
from ticketing.jobs.tasks import ANNOUNCED, SWEEPS


@pytest.mark.parametrize("name", SWEEPS)
async def test_every_sweep_runs(worker: Container, name: str) -> None:
    await SWEEPS[name].run(worker)


@pytest.mark.parametrize("topic", Topic)
async def test_every_message_is_taken_and_one_about_nothing_does_no_harm(
    worker: Container, topic: Topic
) -> None:
    job = ANNOUNCED[topic]
    takes_ids = any(
        parameter.kind is parameter.VAR_POSITIONAL
        for parameter in inspect.signature(job.run).parameters.values()
    )
    await job.run(worker, *([uuid4(), uuid4()] if takes_ids else []))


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


async def test_what_there_is_no_reason_to_keep_is_forgotten(
    organiser: Organiser, worker: Container, superuser: asyncpg.Connection, clock: Clock
) -> None:
    async def callback(*, handled: bool) -> int:
        kept: int = await superuser.fetchval(
            """
            WITH long_ago AS (SELECT now() - interval '61 days' AS at)
            INSERT INTO provider_events (provider, body, body_hash, received_at, handled_at)
            SELECT 'liqpay', '{}', $1, at, CASE WHEN $2 THEN at END FROM long_ago RETURNING id
            """,
            uuid4().bytes,
            handled,
        )
        return kept

    old, open_still = await callback(handled=True), await callback(handled=False)
    ended = organiser.owner.principal.session_id
    await superuser.execute(
        "UPDATE sessions SET ended_at = now() - interval '91 days', ended_because = 'signed_out'"
        " WHERE id = $1",
        ended,
    )
    alive = (await organiser.member(organiser.owner.principal.role)).principal.session_id
    callbacks, sessions = await worker.upkeep.forget()
    assert (callbacks, sessions) >= (1, 1)
    left = await superuser.fetch(
        "SELECT id FROM provider_events WHERE id = ANY($1)", [old, open_still]
    )
    assert [row["id"] for row in left] == [open_still], "nobody has looked at that one yet"
    left = await superuser.fetch("SELECT id FROM sessions WHERE id = ANY($1)", [ended, alive])
    assert [row["id"] for row in left] == [alive]
    await superuser.execute("DELETE FROM provider_events WHERE id = $1", open_still)


async def test_work_that_nobody_does_is_counted(
    organiser: Organiser, shop: Shop, worker: Container, superuser: asyncpg.Connection
) -> None:
    before = await worker.upkeep.look_for_overdue()
    purchase = await shop.hold(await put_on(organiser), [1])
    await superuser.execute(
        "UPDATE orders SET created_at = now() - interval '1 hour',"
        " hold_expires_at = now() - interval '6 minutes' WHERE id = $1",
        purchase.id,
    )
    counted = await worker.upkeep.look_for_overdue()
    assert counted["holds"] == before["holds"] + 1
    assert worker.metrics.overdue.labels("holds")._value.get() == counted["holds"]


async def test_books_that_do_not_add_up_are_counted(
    organiser: Organiser, shop: Shop, worker: Container, superuser: asyncpg.Connection
) -> None:
    purchase = await shop.buy(await put_on(organiser), [1])
    change = "UPDATE orders SET fee_kop = fee_kop + $2 WHERE id = $1"
    await superuser.execute(change, purchase.id, 1)
    _, broken = await worker.reports.verify()
    assert [(item.organiser_id, item.examples) for item in broken] == [
        (organiser.id, [str(purchase.id)])
    ]
    assert worker.metrics.registry.get_sample_value("ticketing_broken_rules") == 1
    await superuser.execute(change, purchase.id, -1)
    assert (await worker.reports.verify())[1] == []
    assert worker.metrics.registry.get_sample_value("ticketing_broken_rules") == 0


async def test_a_sweep_finds_what_no_message_told_of(
    organiser: Organiser, shop: Shop, worker: Container, superuser: asyncpg.Connection
) -> None:
    """All messages are lost: the event is still paid back, and the letters still go out."""
    show = await put_on(organiser)
    purchase, held = await shop.buy(show, [1]), await shop.hold(show, [2])
    await organiser.owner.post(f"/v1/organiser/events/{show.id}/cancel")
    assert await worker.refunds.refund_cancelled() == 2
    assert await worker.refunds.refund_cancelled() == 0
    await worker.refunds.send_due()
    assert (await purchase.see())["status"] == "refunded"
    assert (await held.see())["status"] == "cancelled"
    assert await worker.letters.send_due() >= 2
    waiting = await superuser.fetchval(
        "SELECT count(*) FROM letters WHERE organiser_id = $1 AND status = 'waiting'", organiser.id
    )
    assert waiting == 0


async def test_one_order_that_cannot_be_refunded_does_not_stop_the_others(
    organiser: Organiser, shop: Shop, worker: Container, monkeypatch: pytest.MonkeyPatch
) -> None:
    show = await put_on(organiser)
    orders = [await shop.buy(show, [place]) for place in (1, 2, 3)]
    await organiser.owner.post(f"/v1/organiser/events/{show.id}/cancel")
    refund = worker.refunds._refund_cancelled_order

    async def fail_for_one(organiser_id: UUID, order_id: UUID) -> None:
        if order_id == orders[1].id:
            raise RuntimeError("the test wants it to fail")
        await refund(organiser_id, order_id)

    with monkeypatch.context() as patch:
        patch.setattr(worker.refunds, "_refund_cancelled_order", fail_for_one)
        async with asyncio.timeout(10):
            assert await worker.refunds.refund_event(organiser.id, show.id) == 2
    assert await worker.refunds.refund_event(organiser.id, show.id) == 1
