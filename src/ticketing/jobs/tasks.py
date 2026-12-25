"""What the workers do.

Every job can run at any time and any number of times: whether something is due is written in the
database and decided there under a lock. A message only says where to look. So a message that is
lost, late or doubled does no harm, and nothing here is retried by Celery. What did not work out
stays due, and the sweeps below find it again.
"""

from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass
from datetime import timedelta
from enum import StrEnum

from celery.schedules import crontab

from ticketing.container import Container
from ticketing.db.outbox import Topic


class Queue(StrEnum):
    """Work that waits for something slow has queues and workers of its own, so a mail server that
    takes a minute per letter holds up letters and not somebody's payment."""

    PAYMENTS = "payments"
    SWEEPS = "sweeps"
    LETTERS = "letters"
    FISCAL = "fiscal"


@dataclass(frozen=True, slots=True)
class Job:
    """What to do about a message, given the ids in it: an organiser's and one of its objects'."""

    queue: Queue
    run: Callable[..., Awaitable[object]]
    limit_s: int = 60


@dataclass(frozen=True, slots=True)
class Sweep:
    """What to look for from time to time."""

    queue: Queue
    run: Callable[[Container], Awaitable[object]]
    every: timedelta | crontab
    limit_s: int = 120


ANNOUNCED: Mapping[Topic, Job] = {
    # The message says that callbacks have come, and one run takes all of them.
    Topic.HANDLE_CALLBACKS: Job(Queue.PAYMENTS, lambda do: do.payments.handle_callbacks()),
    Topic.CHECK_PAYMENT: Job(Queue.PAYMENTS, lambda do, *ids: do.payments.check(*ids)),
    Topic.SEND_REFUND: Job(Queue.PAYMENTS, lambda do, *ids: do.refunds.send(*ids)),
    Topic.REFUND_EVENT: Job(
        Queue.PAYMENTS, lambda do, *ids: do.refunds.refund_event(*ids), limit_s=600
    ),
    Topic.REGISTER_RECEIPT: Job(Queue.FISCAL, lambda do, *ids: do.fiscal.register(*ids)),
    Topic.SEND_LETTER: Job(Queue.LETTERS, lambda do, *ids: do.letters.send(*ids)),
}

# Times of day are in Kyiv.
SWEEPS: Mapping[str, Sweep] = {
    "holds.expire": Sweep(
        Queue.SWEEPS, lambda do: do.orders.expire_due(), every=timedelta(seconds=5)
    ),
    "payments.handle_forgotten": Sweep(
        Queue.PAYMENTS, lambda do: do.payments.handle_callbacks(), every=timedelta(seconds=30)
    ),
    "payments.check_due": Sweep(
        Queue.PAYMENTS, lambda do: do.payments.check_due(), every=timedelta(seconds=30)
    ),
    "refunds.send_due": Sweep(
        Queue.PAYMENTS, lambda do: do.refunds.send_due(), every=timedelta(minutes=1)
    ),
    "events.refund_cancelled": Sweep(
        Queue.PAYMENTS,
        lambda do: do.refunds.refund_cancelled(),
        every=timedelta(minutes=1),
        limit_s=600,
    ),
    "fiscal.register_due": Sweep(
        Queue.FISCAL, lambda do: do.fiscal.register_due(), every=timedelta(seconds=10)
    ),
    # Twice, in case the first is lost. The second finds the shift closed.
    "fiscal.close_day": Sweep(
        Queue.FISCAL, lambda do: do.fiscal.close_day(), every=crontab(hour=23, minute="50,55")
    ),
    "letters.send_due": Sweep(
        Queue.LETTERS, lambda do: do.letters.send_due(), every=timedelta(minutes=1)
    ),
    "upkeep.look_for_overdue": Sweep(
        Queue.SWEEPS, lambda do: do.upkeep.look_for_overdue(), every=timedelta(minutes=1)
    ),
    "upkeep.look_at_certificate": Sweep(
        Queue.SWEEPS, lambda do: do.upkeep.look_at_certificate(), every=timedelta(minutes=10)
    ),
    "upkeep.keep_partitions": Sweep(
        Queue.SWEEPS, lambda do: do.upkeep.keep_partitions(), every=timedelta(hours=1)
    ),
    "upkeep.forget": Sweep(
        Queue.SWEEPS, lambda do: do.upkeep.forget(), every=crontab(hour=3, minute=30), limit_s=600
    ),
    "payments.reconcile": Sweep(
        Queue.SWEEPS,
        lambda do: do.reconciliation.last_two_days(),
        every=crontab(hour=4, minute=15),
        limit_s=1200,
    ),
    "reports.verify": Sweep(
        Queue.SWEEPS,
        lambda do: do.reports.verify(),
        every=crontab(hour=4, minute=45),
        limit_s=1200,
    ),
}
