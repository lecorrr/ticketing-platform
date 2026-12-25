"""The program as separate processes, started the way a server starts them."""

import os
import re
import signal
import socket
import subprocess
import sys
import tempfile
import time
from base64 import urlsafe_b64encode
from pathlib import Path
from types import TracebackType
from typing import Any, Self

import httpx

from tests.support.simulators import ENVIRONMENT

ROOT = Path(__file__).parents[2]
# The bytes 0 to 31, as good a key as any here.
KEY = urlsafe_b64encode(bytes(range(32))).decode().rstrip("=")


def free_port() -> int:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port: int = probe.getsockname()[1]
        return port


class Processes:
    def __init__(
        self, *, database: str, services: dict[str, str], open_files: int | None = None
    ) -> None:
        # In a shell of its own, so that the limit is not that of the tests.
        limit = f"ulimit -Sn {open_files}; " if open_files else ""
        self._shell = ["sh", "-c", f'{limit}exec "$@"', "sh"]
        self.ports = {name: free_port() for name in ("api", "simulators")}
        self.metrics: dict[str, int] = {}
        self._running: dict[str, subprocess.Popen[bytes]] = {}
        self._logs = Path(tempfile.mkdtemp(prefix="ticketing-processes-"))
        self.deaths = self._logs / "deaths"
        providers = f"http://127.0.0.1:{self.ports['simulators']}"
        self._environment = {
            **os.environ,
            **{
                key: providers if key.endswith("_URL") else value
                for key, value in ENVIRONMENT.items()
            },
            "SIMULATOR_RETRY_AFTER_S": "0.2",
            "TICKETING_ENVIRONMENT": "test",
            "TICKETING_PUBLIC_URL": f"http://127.0.0.1:{self.ports['api']}",
            "TICKETING_REDIS_URL": f"redis://{services['Redis']}/15",
            "TICKETING_BROKER_URL": f"amqp://test:test@{services['RabbitMQ']}//",
            "TICKETING_SECRET_KEY": KEY,
            "TICKETING_TICKET_KEY": KEY,
            "TICKETING_SMTP_URL": "smtp://127.0.0.1:55025",
            "TICKETING_TRUSTED_PROXIES": "127.0.0.1/32",
        }
        self._address = f"127.0.0.1:55432/{database}".replace(
            "127.0.0.1:55432", services["PostgreSQL"]
        )

    def _start(self, name: str, *command: str, role: str) -> None:
        self.metrics[name] = free_port()
        environment = self._environment | {
            "TICKETING_DATABASE_URL": f"postgresql://ticketing_{role}:test@{self._address}",
            "TICKETING_METRICS_PORT": str(self.metrics[name]),
        }
        with (self._logs / f"{name}.log").open("ab") as log:
            self._running[name] = subprocess.Popen(
                [*self._shell, sys.executable, "-m", *command],
                cwd=ROOT,
                env=environment,
                stdout=log,
                stderr=subprocess.STDOUT,
                # So that killing a worker takes its children along.
                start_new_session=True,
            )

    def start(self, name: str) -> None:
        program = "ticketing.cli"
        match name:
            case "api":
                self._start(name, program, "serve", "--port", str(self.ports[name]), role="api")
            case "simulators":
                port = str(self.ports[name])
                options = ["--factory", "simulators.app:create_app", "--port", port]
                self._start(name, "uvicorn", *options, "--log-level", "warning", role="api")
            case "worker":
                self._start(name, program, "worker", "--concurrency", "2", role="worker")
            case "scheduler":
                state = str(self._logs / "beat")
                self._start(name, program, "scheduler", "--state", state, role="worker")
            case "deadly worker":
                self._start(name, "tests.support.deadly_worker", str(self.deaths), role="worker")
            case _:
                self._start(name, program, name, role="worker")

    def run(self, *command: str) -> str:
        """One command, from beginning to end."""
        done = subprocess.run(
            [sys.executable, "-m", "ticketing.cli", *command],
            cwd=ROOT,
            env=self._environment
            | {"TICKETING_DATABASE_URL": f"postgresql://ticketing_worker:test@{self._address}"},
            capture_output=True,
            text=True,
            timeout=60,
            check=False,
        )
        assert done.returncode == 0, done.stdout + done.stderr
        return done.stdout

    def kill(self, name: str) -> None:
        """Without a warning, the way a machine dies."""
        os.killpg(self._running[name].pid, signal.SIGKILL)
        self._running.pop(name).wait()

    def stop(self, name: str) -> int:
        """Politely. Returns how it ended."""
        process = self._running.pop(name)
        process.send_signal(signal.SIGTERM)
        return process.wait(timeout=30)

    def tasks(self) -> dict[tuple[str, str], int]:
        """What the worker has counted, by task and result. Failures are on its list from the
        start, with a zero."""
        answer = httpx.get(f"http://127.0.0.1:{self.metrics['worker']}/metrics")
        counted = re.findall(
            r'ticketing_tasks_total\{result="(.+?)",task="(.+?)"\} (\d+)', answer.text
        )
        return {(task, result): int(number) for result, task, number in counted if int(number)}

    def log(self, name: str) -> str:
        return (self._logs / f"{name}.log").read_text()

    async def wait_for(self, name: str, path: str) -> None:
        port = self.ports.get(name) or self.metrics[name]
        deadline = time.monotonic() + 30
        async with httpx.AsyncClient() as client:
            while time.monotonic() < deadline:
                try:
                    answer = await client.get(f"http://127.0.0.1:{port}{path}")
                    if answer.status_code == 200:
                        return
                except httpx.TransportError:
                    pass
                assert self._running[name].poll() is None, self.log(name)
                time.sleep(0.1)  # noqa: ASYNC251 - nothing else runs on this loop
        raise AssertionError(f"{name} did not start\n{self.log(name)}")

    def __enter__(self) -> Self:
        return self

    def __exit__(
        self,
        kind: type[BaseException] | None,
        error: BaseException | None,
        trace: TracebackType | None,
    ) -> None:
        for name in list(self._running):
            self.kill(name)
        for log in self._logs.iterdir():
            log.unlink()
        self._logs.rmdir()

    def state(self) -> dict[str, Any]:
        answer = httpx.get(f"http://127.0.0.1:{self.ports['simulators']}/sim/state")
        seen: dict[str, Any] = answer.json()
        return seen
