"""Logs, metrics and traces. They carry ids and never what a person typed."""

import json
import logging
from collections.abc import Iterable, Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from typing import Any, TextIO

import httpx
from opentelemetry import context, trace
from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
from opentelemetry.instrumentation.celery import CeleryInstrumentor
from opentelemetry.instrumentation.httpx import HTTPXClientInstrumentor
from opentelemetry.instrumentation.sqlalchemy import SQLAlchemyInstrumentor
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import BatchSpanProcessor
from opentelemetry.sdk.trace.sampling import ParentBased, TraceIdRatioBased
from opentelemetry.trace.propagation.tracecontext import TraceContextTextMapPropagator
from prometheus_client import CollectorRegistry, Counter, Gauge, Histogram
from sqlalchemy import Engine

from ticketing.core.payments import Provider

_PLAIN_FIELDS = frozenset(vars(logging.makeLogRecord({}))) | {"message", "asctime", "taskName"}
_PROPAGATOR = TraceContextTextMapPropagator()
_FAST = (0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1, 2.5, 5, 10)


class JsonLines(logging.Formatter):
    """One JSON object a line, with whatever was passed as `extra` beside the message."""

    def __init__(self, service: str, version: str) -> None:
        super().__init__()
        self._about = {"service": service, "version": version}

    def format(self, record: logging.LogRecord) -> str:
        line: dict[str, Any] = {
            "at": datetime.fromtimestamp(record.created, tz=UTC).isoformat(timespec="milliseconds"),
            "level": record.levelname.lower(),
            "logger": record.name,
            "message": record.getMessage(),
            **self._about,
        }
        span = trace.get_current_span().get_span_context()
        if span.is_valid:
            line["trace_id"] = trace.format_trace_id(span.trace_id)
        line |= {key: value for key, value in vars(record).items() if key not in _PLAIN_FIELDS}
        if record.exc_info:
            line["error"] = self.formatException(record.exc_info)
        return json.dumps(line, ensure_ascii=False, default=str)


def start_logging(service: str, version: str, level: str, stream: TextIO) -> None:
    handler = logging.StreamHandler(stream)
    handler.setFormatter(JsonLines(service, version))
    logging.basicConfig(level=level, handlers=[handler], force=True)
    # The program's own access log says the same with the request's id, httpx logs whole
    # addresses, and fontTools reports every glyph it leaves out of a ticket.
    # Celery would write two lines for every task, and there is one every few seconds.
    for name in ("uvicorn.access", "httpx", "httpcore", "fontTools", "celery"):
        logging.getLogger(name).setLevel(logging.WARNING)


def start_tracing(
    otlp_url: str, *, service: str, version: str, environment: str, ratio: float
) -> None:
    """Send spans to a collector: what this process receives, sends and asks the database."""
    provider = TracerProvider(
        resource=Resource.create(
            {
                "service.name": f"ticketing-{service}",
                "service.version": version,
                "deployment.environment.name": environment,
            }
        ),
        sampler=ParentBased(TraceIdRatioBased(ratio)),
    )
    provider.add_span_processor(BatchSpanProcessor(OTLPSpanExporter(f"{otlp_url}/v1/traces")))
    trace.set_tracer_provider(provider)
    CeleryInstrumentor().instrument()


def trace_queries(engine: Engine) -> None:
    """Statements with placeholders; the values stay out of the trace."""
    SQLAlchemyInstrumentor().instrument(engine=engine)


def trace_requests(client: httpx.AsyncClient) -> None:
    HTTPXClientInstrumentor.instrument_client(client)


def trace_parent() -> str | None:
    """The current trace as text, for a message that will be handled later by another process."""
    carrier: dict[str, str] = {}
    _PROPAGATOR.inject(carrier)
    return carrier.get("traceparent")


@contextmanager
def continuing(parent: str | None) -> Iterator[None]:
    """Work inside the trace that `trace_parent` wrote down."""
    if parent is None:
        yield
        return
    token = context.attach(_PROPAGATOR.extract({"traceparent": parent}))
    try:
        yield
    finally:
        context.detach(token)


class Metrics:
    """Everything that is counted. Labels take values from closed lists, never ids or addresses,
    because every new value is a new time series.

    A worker's processes count each for itself; `multiprocess_mode` says what a gauge is taken
    all together."""

    def __init__(self, registry: CollectorRegistry | None = None) -> None:
        self.registry = registry or CollectorRegistry()
        self.request_seconds = Histogram(
            "ticketing_http_request_seconds",
            "Time to answer an HTTP request",
            ["method", "route", "status"],
            buckets=_FAST,
            registry=self.registry,
        )
        self.holds = Counter(
            "ticketing_holds_total",
            "Attempts to hold places, by how they ended",
            ["outcome"],
            registry=self.registry,
        )
        self.places = Counter(
            "ticketing_places_total",
            "Places that changed hands",
            ["change"],
            registry=self.registry,
        )
        self.payments = Counter(
            "ticketing_payments_total",
            "Payments that got an answer",
            ["provider", "status"],
            registry=self.registry,
        )
        self.outcomes = Counter(
            "ticketing_payment_outcomes_total",
            "What was done with money that arrived",
            ["outcome"],
            registry=self.registry,
        )
        self.refunds = Counter(
            "ticketing_refunds_total",
            "Refunds that got an answer",
            ["provider", "status"],
            registry=self.registry,
        )
        self.callbacks = Counter(
            "ticketing_callbacks_total",
            "Callbacks from payment providers",
            ["provider", "result"],
            registry=self.registry,
        )
        self.provider_seconds = Histogram(
            "ticketing_provider_request_seconds",
            "Time a provider took to answer",
            ["provider", "operation", "result"],
            buckets=(0.05, 0.1, 0.25, 0.5, 1, 2.5, 5, 10, 20),
            registry=self.registry,
        )
        self.circuit_open = Gauge(
            "ticketing_provider_circuit_open",
            "1 while requests to a provider are held back because it keeps failing",
            ["provider"],
            registry=self.registry,
            multiprocess_mode="livemax",
        )
        self.outbox_waiting = Gauge(
            "ticketing_outbox_waiting",
            "Messages not handed to RabbitMQ yet",
            registry=self.registry,
            multiprocess_mode="mostrecent",
        )
        self.outbox_oldest_seconds = Gauge(
            "ticketing_outbox_oldest_seconds",
            "Age of the oldest message not handed to RabbitMQ yet",
            registry=self.registry,
            multiprocess_mode="mostrecent",
        )
        self.partition_days_left = Gauge(
            "ticketing_partition_days_left",
            "Days until a partitioned table has no partition for a new row",
            ["parent"],
            registry=self.registry,
            multiprocess_mode="mostrecent",
        )
        self.log_archive_fails = Gauge(
            "ticketing_log_archive_fails",
            "1 while PostgreSQL cannot copy its log to the backups",
            registry=self.registry,
            multiprocess_mode="mostrecent",
        )
        self.backup_age_seconds = Gauge(
            "ticketing_backup_age_seconds",
            "Age of the last base backup",
            registry=self.registry,
            multiprocess_mode="mostrecent",
        )
        self.offsite_age_seconds = Gauge(
            "ticketing_offsite_age_seconds",
            "Time since the backups were last sent away from this machine",
            registry=self.registry,
            multiprocess_mode="mostrecent",
        )
        self.certificate_ends = Gauge(
            "ticketing_certificate_ends_timestamp_seconds",
            "When browsers stop accepting the site's certificate; 0 if they refuse it now",
            ["site"],
            registry=self.registry,
            multiprocess_mode="mostrecent",
        )
        self.overdue = Gauge(
            "ticketing_overdue",
            "Work whose time came more than five minutes ago",
            ["kind"],
            registry=self.registry,
            multiprocess_mode="mostrecent",
        )
        self.tasks = Counter(
            "ticketing_tasks_total",
            "Background tasks, by how they ended",
            ["task", "result"],
            registry=self.registry,
        )
        self.differences = Gauge(
            "ticketing_reconciliation_differences",
            "Payments where our books and the provider's disagree, at the last comparison",
            ["provider"],
            registry=self.registry,
            multiprocess_mode="mostrecent",
        )
        self.broken_rules = Gauge(
            "ticketing_broken_rules",
            "Rules about seats and money that did not hold at the last look at all rows",
            registry=self.registry,
            multiprocess_mode="mostrecent",
        )
        self.letter_seconds = Histogram(
            "ticketing_letter_seconds",
            "Time from the moment a letter is asked for until the mail server has it",
            ["kind"],
            buckets=(1, 2, 5, 10, 30, 60, 120, 300, 900, 3600),
            registry=self.registry,
        )
        self.waiting = Counter(
            "ticketing_waiting_room_total",
            "Visitors of waiting rooms",
            ["step"],
            registry=self.registry,
        )
        self.live_clients = Gauge(
            "ticketing_live_clients",
            "Browsers following a seat map",
            registry=self.registry,
            multiprocess_mode="livesum",
        )

    def start_at_zero(self, *, tasks: Iterable[str]) -> None:
        """The counters of failures that alerts watch. A series that begins with 1 looks to
        Prometheus as if it had been 1 all along, and the first failure would go unnoticed."""
        for task in tasks:
            self.tasks.labels(task, "failed")
        for provider in Provider:
            self.refunds.labels(provider, "failed")
