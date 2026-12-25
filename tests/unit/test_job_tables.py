"""The tables that say what the workers do have to fit everything that refers to them."""

from ticketing.db.outbox import Topic
from ticketing.jobs.tasks import ANNOUNCED, SWEEPS


def test_every_topic_has_a_job() -> None:
    assert set(ANNOUNCED) == set(Topic)


def test_no_sweep_has_the_name_of_a_topic() -> None:
    assert not set(SWEEPS) & {topic.value for topic in Topic}
