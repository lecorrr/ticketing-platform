import io
import json
import logging

import pytest
from opentelemetry import trace
from opentelemetry.sdk.trace import TracerProvider

from ticketing.telemetry import JsonLines, continuing, trace_parent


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


def test_a_trace_goes_on_in_another_process(lines: tuple[logging.Logger, io.StringIO]) -> None:
    logger, stream = lines
    tracer = TracerProvider().get_tracer("test")
    assert trace_parent() is None
    with tracer.start_as_current_span("request") as span:
        written_down = trace_parent()
    with continuing(written_down), tracer.start_as_current_span("task") as later:
        logger.info("in the task")
        assert later.get_span_context().trace_id == span.get_span_context().trace_id
    with continuing(None):
        assert not trace.get_current_span().get_span_context().is_valid
    line = json.loads(stream.getvalue())
    assert line["trace_id"] == trace.format_trace_id(span.get_span_context().trace_id)
