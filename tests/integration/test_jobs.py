"""From a row in the outbox to work that is done, first with the pieces and then with every
process of the program running for real."""

import asyncio
import math
import signal
import time
from collections import Counter
from collections.abc import AsyncIterator, Awaitable, Callable
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID, uuid4

import asyncpg
import httpx
import pytest
from kombu.exceptions import OperationalError
from sqlalchemy.ext.asyncio import AsyncSession

from simulators.organiser import Organiser as ApiOrganiser
from tests.integration.conftest import SERVICES
from tests.support.post import PostBox
from tests.support.processes import Processes
from tests.support.settings import DATABASE
from tests.support.shows import PLAN
from ticketing.container import Container
from ticketing.core.errors import UnavailableError
from ticketing.db.migrations import upgrade
from ticketing.db.outbox import Message, Topic, announce
from ticketing.jobs.app import (
    DELIVERY_LIMIT,
    DeadLetter,
    create_celery,
    declare_queues,
    read_dead_letters,
    send,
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
    assert read("ticketing_offsite_age_seconds") == math.inf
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


async def eventually[T](look: Callable[[], Awaitable[T | None]], what: str) -> T:
    deadline = time.monotonic() + 20
    while time.monotonic() < deadline:
        if (found := await look()) is not None:
            return found
        await asyncio.sleep(0.1)
    raise AssertionError(f"in twenty seconds {what} did not happen")


@pytest.fixture(scope="module")
async def client(running: Processes) -> AsyncIterator[httpx.AsyncClient]:
    async with httpx.AsyncClient(base_url=f"http://127.0.0.1:{running.ports['api']}") as made:
        yield made


@pytest.fixture(scope="module")
async def event(running: Processes, client: httpx.AsyncClient) -> tuple[ApiOrganiser, str]:
    email = f"{uuid4().hex}@example.com"
    said = running.run(
        "create-organiser", "--name", "Джерело", "--owner-email", email, "--owner-name", "Ірина"
    )
    owner = await ApiOrganiser.enrol(
        client, invitation=said.split()[-1], email=email, password="nine green umbrellas"
    )
    hall = await owner.add_hall("Мала сцена", "Київ", "вул. Садова, 3", PLAN)
    zones = [
        {"name": "Сидячі", "price_kop": 50000, "covers": [{"section": "Партер"}]},
        {"name": "Стоячі", "price_kop": 20000, "covers": [{"section": "Фан-зона"}]},
    ]
    return owner, await owner.put_on("Дерево роду", hall, zones, starts_in=timedelta(days=9))


async def start_to_pay(
    client: httpx.AsyncClient, event: str, place: int, provider: str
) -> tuple[str, dict[str, str], dict[str, Any]]:
    order = await client.post(
        f"/v1/events/{event}/orders",
        json={"email": f"{uuid4().hex}@example.com", "name": "Марко", "places": [place]},
        headers={"idempotency-key": str(uuid4())},
    )
    assert order.status_code == 201, order.text
    made = order.json()
    path, headers = f"/v1/orders/{made['id']}", {"x-order-token": made["token"]}
    form = await client.post(f"{path}/payments", json={"provider": provider}, headers=headers)
    assert form.status_code == 201, form.text
    return path, headers, form.json()


async def pay(form: dict[str, Any]) -> None:
    async with httpx.AsyncClient() as browser:
        if form["method"] == "POST":
            url = form["url"].replace("/api/3/checkout", "/sim/liqpay/pay")
            paid = await browser.post(url, data=form["fields"])
        else:
            start, _, invoice = form["url"].partition("/pay/")
            paid = await browser.post(f"{start}/sim/monobank/{invoice}/pay")
        assert paid.json() == {"status": "success"}


async def until_paid(
    client: httpx.AsyncClient, path: str, headers: dict[str, str]
) -> dict[str, Any]:
    async def look() -> dict[str, Any] | None:
        seen: dict[str, Any] = (await client.get(path, headers=headers)).json()
        return seen if seen["status"] == "paid" else None

    return await eventually(look, "the order was paid")


@pytest.mark.parametrize("provider", ["liqpay", "monobank"])
async def test_from_the_invitation_to_the_letter_with_the_tickets(
    running: Processes, client: httpx.AsyncClient, event: tuple[ApiOrganiser, str], provider: str
) -> None:
    owner, event_id = event
    place = {"liqpay": 1, "monobank": 2}[provider]
    path, headers, form = await start_to_pay(client, event_id, place, provider)
    await pay(form)
    order = await until_paid(client, path, headers)

    async def registered() -> str | None:
        seen = await owner.call("GET", f"/v1/organiser{path.removeprefix('/v1')}")
        code: str | None = seen["receipts"][0]["fiscal_code"]
        return code

    await eventually(registered, "the sale was registered")
    async with httpx.AsyncClient() as mail:

        async def arrived() -> dict[str, Any] | None:
            letters = await PostBox(mail).letters_to(order["email"])
            return letters[0] if letters else None

        letter = await eventually(arrived, "the letter arrived")
    assert "Дерево роду" in letter["Subject"]
    assert len(letter["Attachments"]) == 1
    # Sweeps would have found all of this later. It was the messages that did it now.
    counted = running.tasks()
    for topic in (Topic.HANDLE_CALLBACKS, Topic.REGISTER_RECEIPT, Topic.SEND_LETTER):
        assert counted.get((topic.value, "done")), counted
    assert not [task for task, result in counted if result == "failed"], running.log("worker")


async def test_a_browser_sees_a_seat_go(
    client: httpx.AsyncClient, event: tuple[ApiOrganiser, str]
) -> None:
    async with client.stream("GET", f"/v1/events/{event[1]}/live") as stream:
        assert stream.headers["content-type"].startswith("text/event-stream")
        lines = stream.aiter_lines()
        assert (await anext(lines)).startswith("retry: ")
        await start_to_pay(client, event[1], 13, "liqpay")
        async with asyncio.timeout(5):
            told = [line async for line in _until(lines, "data:")]
    assert told[-2:] == ["event: change", 'data: {"taken":[13],"freed":[]}']


async def _until(lines: AsyncIterator[str], start: str) -> AsyncIterator[str]:
    async for line in lines:
        yield line
        if line.startswith(start):
            return


async def test_a_limit_is_for_one_visitor_and_not_for_everybody_behind_the_proxy(
    client: httpx.AsyncClient,
) -> None:
    async def try_to_sign_in(address: str) -> int:
        answer = await client.post(
            "/v1/staff/sign-in",
            json={"email": f"{uuid4().hex}@example.com", "password": "wrong"},
            headers={"x-forwarded-for": address},
        )
        return answer.status_code

    tries = [await try_to_sign_in("198.51.100.1") for _ in range(60)]
    assert tries[0] == 401
    assert tries[-1] == 429
    assert await try_to_sign_in("198.51.100.2") == 401


async def test_nothing_is_lost_when_a_worker_is_killed(
    running: Processes, client: httpx.AsyncClient, event: tuple[ApiOrganiser, str]
) -> None:
    running.kill("worker")
    started = [await start_to_pay(client, event[1], place, "monobank") for place in (3, 4, 5)]
    for _, _, form in started:
        await pay(form)
    path, headers, _ = started[0]
    assert (await client.get(path, headers=headers)).json()["status"] == "awaiting_payment"
    running.start("worker")
    for path, headers, _ in started:
        await until_paid(client, path, headers)
    assert "0 rules broken" in running.run("verify")
    assert not [task for task, result in running.tasks() if result == "failed"]


async def test_a_message_that_kills_whoever_takes_it_is_put_aside(running: Processes) -> None:
    """Otherwise it would go round for ever and nobody behind it would be served."""
    running.stop("scheduler")
    running.stop("worker")
    app = create_celery(f"amqp://test:test@{SERVICES['RabbitMQ']}//")
    message = Message(datetime.now(tz=UTC), 1, Topic.CHECK_PAYMENT, uuid4(), uuid4(), None)
    await asyncio.to_thread(send, app, message)
    running.start("deadly worker")

    async def put_aside() -> list[DeadLetter] | None:
        return await asyncio.to_thread(read_dead_letters, app) or None

    [letter] = await eventually(put_aside, "the message was put aside")
    running.kill("deadly worker")
    assert running.deaths.read_text().count("payments.check\n") == 1 + DELIVERY_LIMIT
    assert (letter.task, letter.queue) == ("payments.check", "payments")
    assert letter.ids == [str(name) for name in message.ids]
    assert abs(datetime.now(tz=UTC) - letter.put_aside_at) < timedelta(minutes=1)

    # RabbitMQ would drop it by itself after the twentieth look.
    for _ in range(25):
        assert await put_aside() == [letter]
    shown = running.run("dead-letters")
    assert letter.ids[1] in shown
    assert shown.endswith("\n1 dead letters\n")
    assert running.run("dead-letters", "--drop").endswith("\n1 dead letters, now deleted\n")
    assert running.run("dead-letters") == "0 dead letters\n"


async def test_every_process_stops_when_told_to(running: Processes) -> None:
    running.start("worker")
    running.start("scheduler")
    for name in ("worker", "scheduler"):
        await running.wait_for(name, "/metrics")
    for name in ("scheduler", "relay", "worker", "api"):
        # uvicorn answers what it was asked, and then ends by the signal it was sent.
        assert running.stop(name) in (0, -signal.SIGTERM), running.log(name)[-2000:]
    assert '"message": "stopped"' in running.log("api")
