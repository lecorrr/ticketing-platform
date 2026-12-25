import io
import json
import logging

import pytest

from ticketing.telemetry import JsonLines


@pytest.fixture
def lines() -> tuple[logging.Logger, io.StringIO]:
    stream = io.StringIO()
    handler = logging.StreamHandler(stream)
    handler.setFormatter(JsonLines("api", "1.2.3"))
    logger = logging.Logger("test", logging.DEBUG)
    logger.addHandler(handler)
    return logger, stream


def test_a_log_line_is_one_json_object(lines: tuple[logging.Logger, io.StringIO]) -> None:
    logger, stream = lines
    logger.info("paid %s", "twice", extra={"order_id": 7})
    try:
        raise ValueError("first\nsecond")
    except ValueError:
        logger.exception("broken")
    first, second = map(json.loads, stream.getvalue().splitlines())
    assert first.pop("at").endswith("+00:00")
    assert first == {
        "level": "info",
        "logger": "test",
        "message": "paid twice",
        "service": "api",
        "version": "1.2.3",
        "order_id": 7,
    }
    assert second["error"].endswith("ValueError: first\nsecond")
