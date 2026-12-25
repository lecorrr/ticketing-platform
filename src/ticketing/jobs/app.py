"""The Celery application, for the relay that sends, the workers that work and the scheduler."""

from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

from celery import Celery, signals
from celery.schedules import crontab
from kombu.entity import Queue as BrokerQueue

from ticketing.core.errors import ConfigError
from ticketing.db.outbox import Message
from ticketing.jobs.tasks import ANNOUNCED, SWEEPS, Job, Queue, Sweep

# Where a message ends up that has killed its worker several times. Nothing reads it but people.
DEAD_LETTERS = "dead"
# How many times such a message is given out again.
DELIVERY_LIMIT = 5

type Handler = Callable[[str, Job | Sweep, list[str]], None]


def queues() -> list[BrokerQueue]:
    """Quorum queues are written to disk before RabbitMQ confirms a message, and they count
    deliveries, so a message that kills whoever takes it does not go round for ever."""
    working = [
        BrokerQueue(
            name,
            routing_key=name,
            queue_arguments={
                "x-queue-type": "quorum",
                "x-delivery-limit": DELIVERY_LIMIT,
                "x-dead-letter-exchange": "",
                "x-dead-letter-routing-key": DEAD_LETTERS,
            },
        )
        for name in Queue
    ]
    # People look at these, and RabbitMQ would drop a message that was looked at twenty times.
    dead = BrokerQueue(
        DEAD_LETTERS,
        routing_key=DEAD_LETTERS,
        queue_arguments={"x-queue-type": "quorum", "x-delivery-limit": -1},
    )
    return [*working, dead]


def create_celery(broker_url: str | None, handle: Handler | None = None) -> Celery:
    """`handle` does the work. Those who only send leave it out."""
    if not broker_url:
        raise ConfigError("TICKETING_BROKER_URL is not set")
    app = Celery("ticketing", broker=broker_url, set_as_current=False)
    app.conf.update(
        accept_content=["json"],
        task_serializer="json",
        task_ignore_result=True,
        task_queues=queues(),
        task_create_missing_queues=False,
        task_routes={
            **{topic.value: {"queue": job.queue} for topic, job in ANNOUNCED.items()},
            **{name: {"queue": sweep.queue} for name, sweep in SWEEPS.items()},
        },
        # A publish returns when RabbitMQ has the message on disk.
        broker_transport_options={"confirm_publish": True},
        broker_connection_retry_on_startup=True,
        # A message goes back to the queue if the process that works on it dies. It is never
        # lost, and what it asks for may be done twice, which every job here can take.
        task_acks_late=True,
        task_reject_on_worker_lost=True,
        worker_cancel_long_running_tasks_on_connection_loss=False,
        worker_prefetch_multiplier=1,
        # Two uses of short-lived queues that RabbitMQ is about to stop supporting.
        worker_enable_remote_control=False,
        worker_send_task_events=False,
        # In kilobytes. A process that has ever been this large is replaced between two tasks.
        # They need 130 to 160 MB, a third of it shared, and compose.yaml has room for this.
        worker_max_memory_per_child=200_000,
        worker_proc_alive_timeout=30,
        timezone="Europe/Kyiv",
        beat_schedule={
            name: {
                "task": name,
                "schedule": sweep.every,
                # One that waited in the queue until the next one came is not worth running.
                "options": {"expires": _seconds_between(sweep.every)},
            }
            for name, sweep in SWEEPS.items()
        },
    )
    for topic, job in ANNOUNCED.items():
        _add_task(app, topic.value, job, handle or _refuse)
    for name, sweep in SWEEPS.items():
        _add_task(app, name, sweep, handle or _refuse)
    # Logging is set up before Celery starts, and stays as it is.
    signals.setup_logging.connect(_leave_logging_alone)
    signals.before_task_publish.connect(_let_the_worker_drop_it)
    return app


def _add_task(app: Celery, name: str, job: Job | Sweep, handle: Handler) -> None:
    # The hard limit kills the process, for code that hangs without giving the event loop a
    # chance to notice that the time is up.
    # Not shared: by default every Celery application made later would get this one's tasks.
    @app.task(name=name, time_limit=job.limit_s + 30, shared=False)
    def task(*ids: str) -> None:
        handle(name, job, list(ids))


def _seconds_between(every: timedelta | crontab) -> float:
    """What runs at a time of day runs at most once an hour."""
    return every.total_seconds() if isinstance(every, timedelta) else 3600


def _refuse(name: str, job: Job | Sweep, ids: list[str]) -> None:
    raise RuntimeError(f"{name} was run in a process that only sends")


def _leave_logging_alone(**_: Any) -> None:
    return


def _let_the_worker_drop_it(properties: dict[str, Any], **_: Any) -> None:
    """A reminder that waited too long is dropped by the worker that gets it: the header says when.
    Celery tells RabbitMQ as well, and that would put it among the dead letters."""
    properties.pop("expiration", None)


def declare_queues(app: Celery) -> None:
    """Whoever starts first makes the queues, the one for dead letters included."""
    with app.connection_for_write() as connection:
        connection.ensure_connection(max_retries=30, interval_start=1, interval_step=0)
        for queue in app.amqp.queues.values():
            queue(connection.default_channel).declare()


def send(app: Celery, message: Message) -> None:
    """Returns when RabbitMQ has it."""
    app.send_task(message.topic.value, args=[str(name) for name in message.ids])


@dataclass(frozen=True, slots=True)
class DeadLetter:
    task: str
    ids: list[str]
    queue: str
    put_aside_at: datetime


def read_dead_letters(app: Celery, *, drop: bool = False, most: int = 100) -> list[DeadLetter]:
    """They stay where they are, unless told to `drop` those that this returns."""
    found: list[DeadLetter] = []
    last = None
    with app.connection_for_write() as connection:
        channel = connection.default_channel
        while len(found) < most and (raw := channel.basic_get(DEAD_LETTERS)) is not None:
            last = channel.message_to_python(raw)
            death = last.headers["x-death"][0]
            found.append(
                DeadLetter(
                    task=last.headers["task"],
                    ids=last.payload[0],
                    queue=death["queue"],
                    put_aside_at=death["time"].replace(tzinfo=UTC),
                )
            )
        if drop and last is not None:
            channel.basic_ack(last.delivery_tag, multiple=True)
        # What is not acknowledged goes back when the connection ends.
    return found
