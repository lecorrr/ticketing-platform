"""The command line up to where the work starts. tests/integration/test_jobs.py runs the rest."""

import subprocess
import sys

import pytest

from ticketing import __version__, commands
from ticketing.cli import main


def test_it_says_which_version_it_is(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit) as end:
        main(["--version"])
    assert (end.value.code, capsys.readouterr().out) == (0, f"ticketing {__version__}\n")


@pytest.mark.parametrize(
    ("line", "problem"),
    [
        ("", "required: command"),
        ("serve --port 70000", "between 1 and 65535"),
        ("worker --concurrency 0", "at least 1"),
        (
            "create-organiser --name A --owner-email a@b.c --owner-name B --fee-percent 31",
            "0 and 30",
        ),
        ("retry-receipts --organiser everybody", "invalid UUID value"),
        ("reconcile --since yesterday", "invalid fromisoformat value"),
        ("sell", "invalid choice"),
    ],
)
def test_a_wrong_argument_is_named(
    capsys: pytest.CaptureFixture[str], line: str, problem: str
) -> None:
    with pytest.raises(SystemExit) as end:
        main(line.split())
    assert end.value.code == 2
    assert problem in capsys.readouterr().err


def test_a_queue_that_does_not_exist_stops_the_worker(capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["worker", "--queues", "letters,lettres"]) == 2
    assert "no such queue: lettres; there are payments, sweeps" in capsys.readouterr().err


def test_health_is_an_exit_code() -> None:
    assert main(["health", "http://127.0.0.1:1/metrics"]) == 1


def test_health_loads_next_to_nothing() -> None:
    """It runs twice a minute in every container."""
    ask = "main(['health', 'http://127.0.0.1:1/metrics'])"
    code = f"import sys; from ticketing.cli import main; {ask}; print(*sys.modules)"
    done = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=True)
    assert "ticketing.commands" in done.stdout.split()
    assert not {"pydantic", "sqlalchemy", "celery", "fastapi"} & set(done.stdout.split())


@pytest.mark.parametrize(
    ("broken", "code", "said"),
    [
        ([], 0, "3 organisers looked at, 0 rules broken\n"),
        (["sold twice: 1/7"], 1, "sold twice: 1/7\n3 organisers looked at, 1 rules broken\n"),
    ],
)
def test_a_broken_rule_shows_in_the_exit_code(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    broken: list[str],
    code: int,
    said: str,
) -> None:
    monkeypatch.setattr(commands, "verify", lambda: (3, broken))
    assert main(["verify"]) == code
    assert capsys.readouterr().out == said


def test_a_failed_check_shows_in_the_exit_code(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    found = [("Redis", True, "8.0"), ("mail server", False, "refused")]
    monkeypatch.setattr(commands, "doctor", lambda: found)
    assert main(["doctor"]) == 1
    assert "FAIL  mail server" in capsys.readouterr().out
