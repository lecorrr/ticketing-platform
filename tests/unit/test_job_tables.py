"""The tables that say what the workers do have to fit everything that refers to them."""

import pytest

from ticketing.core.errors import ConfigError
from ticketing.db.outbox import Topic
from ticketing.jobs.app import DEAD_LETTERS, create_celery, queues
from ticketing.jobs.tasks import ANNOUNCED, SWEEPS, Queue

BROKER = "amqp://nobody:nothing@localhost:1//"


def test_every_topic_has_a_job() -> None:
    assert set(ANNOUNCED) == set(Topic)


def test_no_sweep_has_the_name_of_a_topic() -> None:
    assert not set(SWEEPS) & {topic.value for topic in Topic}


def test_celery_knows_every_job_and_runs_every_sweep() -> None:
    app = create_celery(BROKER)
    known = {name for name in app.tasks if not name.startswith("celery.")}
    assert known == {*(topic.value for topic in Topic), *SWEEPS}
    assert {entry["task"] for entry in app.conf.beat_schedule.values()} == set(SWEEPS)
    assert set(app.conf.task_routes) == known


def test_every_queue_leads_to_the_dead_letters_after_a_few_deliveries() -> None:
    made = {queue.name: vars(queue)["queue_arguments"] for queue in queues()}
    assert set(made) == {*Queue, DEAD_LETTERS}
    for name in Queue:
        assert made[name]["x-dead-letter-routing-key"] == DEAD_LETTERS
        assert made[name]["x-delivery-limit"] == 5


def test_a_reminder_that_comes_too_late_is_not_a_dead_letter() -> None:
    """The worker drops it. RabbitMQ would put it where people look for messages that kill."""
    app = create_celery("memory://")
    app.send_task("holds.expire", expires=5)
    with app.connection_for_write() as connection:
        sent = connection.default_channel.basic_get(Queue.SWEEPS, no_ack=True)
    assert sent.headers["expires"]
    assert "expiration" not in sent.properties


def test_a_process_that_only_sends_refuses_to_work() -> None:
    app = create_celery(BROKER)
    with pytest.raises(RuntimeError, match=r"holds\.expire was run in a process that only sends"):
        app.tasks["holds.expire"]()


def test_without_a_broker_there_are_no_jobs() -> None:
    with pytest.raises(ConfigError, match="TICKETING_BROKER_URL"):
        create_celery(None)
