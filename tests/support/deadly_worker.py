"""A worker whose every task kills the process it runs in, the way a crash in a C library or the
kernel's out-of-memory killer does. Writes a line to the file it is given before each death."""

import os
import signal
import sys
from pathlib import Path

from ticketing import config
from ticketing.jobs.app import create_celery
from ticketing.jobs.tasks import Job, Queue, Sweep
from ticketing.jobs.worker import run_worker

_deaths = Path(sys.argv[1])


def _die(name: str, _job: Job | Sweep, _ids: list[str]) -> None:
    with _deaths.open("a") as file:
        file.write(f"{name}\n")
    os.kill(os.getpid(), signal.SIGKILL)


if __name__ == "__main__":
    broker = config.load(config.Settings).broker_url
    assert broker is not None
    app = create_celery(broker.get_secret_value(), _die)
    run_worker(app, [Queue.PAYMENTS], concurrency=1)
