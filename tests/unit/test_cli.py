"""The command line up to where the work starts. tests/integration/test_jobs.py runs the rest."""

import subprocess
import sys

import pytest

from ticketing import __version__
from ticketing.cli import main


def test_it_says_which_version_it_is(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit) as end:
        main(["--version"])
    assert (end.value.code, capsys.readouterr().out) == (0, f"ticketing {__version__}\n")


def test_health_is_an_exit_code() -> None:
    assert main(["health", "http://127.0.0.1:1/metrics"]) == 1


def test_health_loads_next_to_nothing() -> None:
    """It runs twice a minute in every container."""
    ask = "main(['health', 'http://127.0.0.1:1/metrics'])"
    code = f"import sys; from ticketing.cli import main; {ask}; print(*sys.modules)"
    done = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=True)
    assert "ticketing.commands" in done.stdout.split()
    assert not {"pydantic", "sqlalchemy", "celery", "fastapi"} & set(done.stdout.split())
