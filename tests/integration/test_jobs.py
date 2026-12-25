"""From a row in the outbox to work that is done, first with the pieces and then with every
process of the program running for real."""

import asyncio
import math
from collections import Counter
from collections.abc import AsyncIterator, Awaitable, Callable
from datetime import timedelta
from uuid import UUID, uuid4

import asyncpg
import pytest
from kombu.exceptions import OperationalError
from sqlalchemy.ext.asyncio import AsyncSession

from tests.integration.conftest import SERVICES
from tests.support.processes import Processes
from tests.support.settings import DATABASE
from ticketing.container import Container
from ticketing.core.errors import UnavailableError
from ticketing.db.migrations import upgrade
from ticketing.db.outbox import Message, Topic, announce
from ticketing.jobs.app import (
    create_celery,
    declare_queues,
)
from ticketing.jobs.relay import Relay
from ticketing.jobs.tasks import Job, Queue, Sweep
from ticketing.jobs.worker import Child


class Broker:
    """Remembers what it was sent. It can go away after so many messages."""

    def __init__(self, lasts_for: int | None = None) -> None:
        self.got: list[Message] = []
        self.lasts_for = lasts_for

    def __call__(self, message: Message) -> None:
        if self.lasts_for is not None and len(self.got) >= self.lasts_for:
            raise OperationalError("RabbitMQ went away")
        self.got.append(message)


def make_relay(worker: Container, broker: Broker) -> Relay:
    return Relay(
        database=worker.database, publish=broker, metrics=worker.metrics, clock=worker.clock
    )


@pytest.fixture
async def _nothing_waits(worker: Container) -> None:
    relay = make_relay(worker, Broker())
    while await relay.hand_over():
        pass


@pytest.mark.usefixtures("_nothing_waits")
async def test_the_relay_waits_for_rabbitmq_and_goes_on(
    worker: Container, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("ticketing.jobs.relay._AFTER_TROUBLE_S", 0.01)
    monkeypatch.setattr("ticketing.jobs.relay._IDLE_S", 0.01)
    broker = Broker(lasts_for=0)
    running = asyncio.create_task(make_relay(worker, broker).run())
    written = await write(worker, 3)
    await asyncio.sleep(0.2)
    assert broker.got == []
    broker.lasts_for = None
    async with asyncio.timeout(5):
        while len(broker.got) < 3:  # noqa: ASYNC110 - the broker has nothing to wait on
            await asyncio.sleep(0.01)
    running.cancel()
    with pytest.raises(asyncio.CancelledError):
        await running
    assert {message.object_id for message in broker.got} == written
    read = worker.metrics.registry.get_sample_value
    assert read("ticketing_outbox_waiting") is not None
    assert read("ticketing_log_archive_fails") == 0
    assert read("ticketing_backup_age_seconds") == math.inf
    assert (read("ticketing_partition_days_left", {"parent": "outbox"}) or 0) > 7


async def write(worker: Container, how_many: int) -> set[UUID]:
    ids = {uuid4() for _ in range(how_many)}
    async with worker.database.as_nobody() as session:
        for object_id in ids:
            await announce(session, Topic.SEND_LETTER, organiser_id=uuid4(), object_id=object_id)
    return ids


@pytest.mark.usefixtures("_nothing_waits")
async def test_a_message_goes_out_once_and_only_if_its_change_was_made(worker: Container) -> None:
    broker = Broker()
    relay = make_relay(worker, broker)
    ids = await write(worker, 3)
    with pytest.raises(LookupError):
        async with worker.database.as_nobody() as session:
            await announce(session, Topic.SEND_LETTER, organiser_id=uuid4(), object_id=uuid4())
            raise LookupError("the change this was about did not work out")
    assert await relay.hand_over() == 3
    assert await relay.hand_over() == 0
    assert {message.object_id for message in broker.got} == ids


@pytest.mark.usefixtures("_nothing_waits")
async def test_messages_wait_while_rabbitmq_is_away(worker: Container) -> None:
    ids = await write(worker, 5)
    broker = Broker(lasts_for=2)
    relay = make_relay(worker, broker)
    with pytest.raises(OperationalError):
        await relay.hand_over()
    await relay.look()
    assert worker.metrics.outbox_waiting._value.get() == 3
    broker.lasts_for = None
    assert await relay.hand_over() == 3
    assert Counter(message.object_id for message in broker.got) == Counter(ids)


@pytest.mark.usefixtures("_nothing_waits")
async def test_a_relay_that_is_told_to_stop_still_writes_down_what_it_sent(
    worker: Container, monkeypatch: pytest.MonkeyPatch
) -> None:
    """It happens with every deploy. Without that, everything it has just sent goes out again."""
    from ticketing.db import outbox

    mark_published, writing = outbox.mark_published, asyncio.Event()

    async def slowly(session: AsyncSession, messages: list[Message]) -> None:
        writing.set()
        await asyncio.sleep(0.05)
        await mark_published(session, messages)

    monkeypatch.setattr(outbox, "mark_published", slowly)
    await write(worker, 3)
    relay = make_relay(worker, Broker())
    running = asyncio.create_task(relay.hand_over())
    await writing.wait()
    running.cancel()
    with pytest.raises(asyncio.CancelledError):
        await running
    await relay.look()
    assert worker.metrics.outbox_waiting._value.get() == 0


@pytest.mark.usefixtures("_nothing_waits")
async def test_several_relays_share_the_work(worker: Container) -> None:
    ids = await write(worker, 500)
    brokers = [Broker() for _ in range(3)]
    relays = [make_relay(worker, broker) for broker in brokers]
    while sum(await asyncio.gather(*(relay.hand_over() for relay in relays))):
        pass
    got = Counter(message.object_id for broker in brokers for message in broker.got)
    assert got == Counter(ids)


@pytest.mark.usefixtures("_nothing_waits")
async def test_what_a_dead_relay_had_taken_is_taken_over(
    worker: Container, superuser: asyncpg.Connection
) -> None:
    from ticketing.db import outbox

    [lost] = await write(worker, 1)
    async with worker.database.as_nobody() as session:
        await outbox.claim(session, how_many=10, lease_s=30)
    broker = Broker()
    relay = make_relay(worker, broker)
    assert await relay.hand_over() == 0, "it belongs to the other relay for thirty seconds"
    await superuser.execute("UPDATE outbox SET claimed_until = now() - interval '1 second'")
    await relay.hand_over()
    assert [message.object_id for message in broker.got] == [lost]


def test_a_task_that_fails_is_counted_and_harms_nobody(web: Container) -> None:
    """Run in a thread of its own, because a worker's process has a loop of its own."""

    async def fail(error: Exception) -> None:
        raise error

    async def hang() -> None:
        await asyncio.sleep(60)

    runs: dict[str, Callable[[Container], Awaitable[object]]] = {
        "done": lambda _: asyncio.sleep(0),
        "unavailable": lambda _: fail(UnavailableError("the database does not answer")),
        "failed": lambda _: fail(ValueError("a mistake")),
        "too slow": lambda _: hang(),
    }
    container = Container(web.settings)
    child = Child(lambda: container)
    counted = {}
    with asyncio.Runner() as runner:
        child._runner, child._container = runner, container
        for name, run in runs.items():
            child.handle(name, Sweep(Queue.SWEEPS, run, every=timedelta(1), limit_s=1), [])
            counted[name] = {
                result: container.metrics.tasks.labels(name, result)._value.get()
                for result in ("done", "unavailable", "failed")
            }
        ids: list[UUID] = []

        async def remember(_: Container, *args: UUID) -> None:
            ids.extend(args)

        wanted = [uuid4(), uuid4()]
        child.handle("ids", Job(Queue.PAYMENTS, remember), [str(name) for name in wanted])
        runner.run(container.close())
    assert ids == wanted
    assert {name: max(got, key=lambda key: got[key]) for name, got in counted.items()} == {
        "done": "done",
        "unavailable": "unavailable",
        "failed": "failed",
        "too slow": "failed",
    }


# From here on with real processes and a real RabbitMQ.


@pytest.fixture(scope="module")
async def running(superuser: asyncpg.Connection) -> AsyncIterator[Processes]:
    database = f"{DATABASE}_processes"
    await superuser.execute(f"DROP DATABASE IF EXISTS {database} WITH (FORCE)")
    await superuser.execute(f"CREATE DATABASE {database} OWNER ticketing_owner")
    owner = f"postgresql://ticketing_owner:test@{SERVICES['PostgreSQL']}/{database}"
    await asyncio.to_thread(upgrade, owner)
    app = create_celery(f"amqp://test:test@{SERVICES['RabbitMQ']}//")
    await asyncio.to_thread(declare_queues, app)
    with app.connection_for_write() as connection:
        for queue in app.amqp.queues:
            # Left over from a run that was killed, it would take half of the messages.
            seen = connection.default_channel.queue_declare(queue, passive=True)
            assert not seen.consumer_count, "a worker of an earlier test run is still running"
            connection.default_channel.queue_purge(queue)
    with Processes(database=database, services=SERVICES) as processes:
        for name in ("simulators", "api", "worker", "relay", "scheduler"):
            processes.start(name)
        await processes.wait_for("simulators", "/health")
        await processes.wait_for("api", "/health/ready")
        for name in ("worker", "relay", "scheduler"):
            await processes.wait_for(name, "/metrics")
        yield processes
