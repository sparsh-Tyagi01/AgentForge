"""OpenTelemetry SDK wiring and explicit allowlisted instruments."""

from base64 import b64encode
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from hashlib import blake2b
from os import getpid
from time import monotonic
from typing import TYPE_CHECKING
from uuid import UUID, uuid4

from opentelemetry.context import Context
from opentelemetry.exporter.otlp.proto.http.metric_exporter import OTLPMetricExporter
from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
from opentelemetry.metrics import Meter
from opentelemetry.sdk.metrics import MeterProvider
from opentelemetry.sdk.metrics.export import PeriodicExportingMetricReader
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import ReadableSpan, TracerProvider
from opentelemetry.sdk.trace.export import BatchSpanProcessor
from opentelemetry.sdk.trace.id_generator import RandomIdGenerator
from opentelemetry.sdk.trace.sampling import ParentBased, TraceIdRatioBased
from opentelemetry.trace import (
    NonRecordingSpan,
    Span,
    SpanContext,
    SpanKind,
    Status,
    StatusCode,
    TraceFlags,
    get_current_span,
    set_span_in_context,
)
from requests import Session as HTTPSession

if TYPE_CHECKING:
    from app.core.config import Settings

ROOT: ContextVar[UUID | None] = ContextVar("agentforge_trace_root", default=None)
BUCKETS = (0.01, 0.025, 0.05, 0.1, 0.2, 0.3, 0.5, 1.0, 2.0, 5.0, 10.0, 30.0, 60.0, 120.0, 300.0)
OPERATIONS = frozenset(
    {
        "api.request",
        "workflow.admission",
        "workflow.advance",
        "workflow.dispatch",
        "worker.attempt",
        "agent.execute",
        "model.inference",
        "model.embedding",
        "tool.provider",
        "tool.http",
        "integration.refresh",
        "security.tool_decision",
    }
)
LABELS = {
    "group": frozenset({"api", "acceptance", "webhook", "debugger", "health"}),
    "status": frozenset(
        {
            "2xx",
            "3xx",
            "4xx",
            "5xx",
            "429",
            "other",
            "COMPLETED",
            "FAILED",
            "CANCELLED",
            "TIMED_OUT",
            "ALLOW",
            "DENY",
            "REQUIRE_APPROVAL",
        }
    ),
    "queue": frozenset({"workflow", "workflow.external"}),
    "operation": frozenset(
        {
            "model.inference",
            "model.embedding",
            "tool.provider",
            "tool.http",
            "integration.refresh",
            "workflow.dispatch",
        }
    ),
    "result": frozenset(
        {"ok", "failed", "timeout", "throttled", "unavailable", "unknown", "retry", "recovered"}
    ),
    "kind": frozenset({"queued", "approval", "running", "unpublished", "input", "output"}),
}
COUNTERS = frozenset(
    {
        "api_requests",
        "run_terminal",
        "worker_attempts",
        "worker_retries",
        "dependency_calls",
        "lease_expired",
        "policy_decisions",
        "provider_tokens",
        "provider_responses",
        "inference_cost_picos",
        "dead_letters",
    }
)
HISTOGRAMS = frozenset(
    {
        "api_duration_seconds",
        "run_duration_seconds",
        "worker_duration_seconds",
        "dependency_duration_seconds",
        "dispatch_lag_seconds",
        "queue_wait_seconds",
    }
)
GAUGES = frozenset({"backlog", "oldest_backlog_seconds", "snapshot_timestamp_seconds"})
UUID_FIELDS = frozenset(
    {
        "correlation_id",
        "organization_id",
        "run_id",
        "workflow_version_id",
        "node_run_id",
        "attempt_id",
        "tool_call_id",
    }
)


def root_span_id(trace: UUID) -> int:
    return (
        int.from_bytes(blake2b(trace.bytes, digest_size=8, person=b"af-request-v1").digest()) or 1
    )


class WorkflowIds(RandomIdGenerator):
    def generate_trace_id(self) -> int:
        root = ROOT.get()
        return root.int if root is not None else super().generate_trace_id()

    def generate_span_id(self) -> int:
        root = ROOT.get()
        return root_span_id(root) if root is not None else super().generate_span_id()


class ModelSpanProcessor(BatchSpanProcessor):
    def on_end(self, span: ReadableSpan) -> None:
        if span.name in {"model.inference", "model.embedding"}:
            super().on_end(span)


def private_session() -> HTTPSession:
    session = HTTPSession()
    session.trust_env = False
    session.max_redirects = 0
    return session


def trace_exporter(origin: str, *, langfuse: tuple[str, str] | None = None) -> OTLPSpanExporter:
    if langfuse is None:
        return OTLPSpanExporter(
            endpoint=origin + "/v1/traces",
            headers={"User-Agent": "AgentForge-OTLP"},
            timeout=2,
            session=private_session(),
        )
    encoded = b64encode(":".join(langfuse).encode()).decode()
    return OTLPSpanExporter(
        endpoint=origin + "/api/public/otel/v1/traces",
        headers={"Authorization": "Basic " + encoded, "x-langfuse-ingestion-version": "4"},
        timeout=2,
        max_request_size=262144,
        session=private_session(),
    )


@dataclass(frozen=True)
class Signals:
    trace: TracerProvider
    meter: Meter
    ratio: float = 1.0
    metrics_provider: MeterProvider | None = None


_active: Signals | None = None
_pid = 0
_service = ""
OVERRIDE: ContextVar[Signals | None] = ContextVar("agentforge_test_signals", default=None)


def configured() -> Signals | None:
    return OVERRIDE.get() or (_active if _pid == getpid() else None)


def configure(settings: "Settings", service: str) -> None:
    global _active, _pid, _service
    if (_pid, _service) == (getpid(), service):
        return
    if not settings.otlp_origin and not settings.langfuse_origin:
        return
    ratio = settings.telemetry_sample_ratio
    resource = Resource(
        {
            "service.name": f"agentforge-{service}",
            "service.instance.id": uuid4().hex,
            "deployment.environment.name": settings.environment,
        }
    )
    tracer = TracerProvider(
        resource=resource, sampler=ParentBased(TraceIdRatioBased(ratio)), id_generator=WorkflowIds()
    )
    readers = []
    if settings.otlp_origin:
        tracer.add_span_processor(
            BatchSpanProcessor(
                trace_exporter(settings.otlp_origin),
                max_queue_size=512,
                max_export_batch_size=64,
                schedule_delay_millis=2000,
                export_timeout_millis=2500,
            )
        )
        readers.append(
            PeriodicExportingMetricReader(
                OTLPMetricExporter(
                    endpoint=settings.otlp_origin + "/v1/metrics",
                    headers={},
                    timeout=2,
                    session=private_session(),
                ),
                export_interval_millis=5000,
                export_timeout_millis=2500,
            )
        )
    if settings.langfuse_origin and settings.langfuse_public_key and settings.langfuse_secret_key:
        tracer.add_span_processor(
            ModelSpanProcessor(
                trace_exporter(
                    settings.langfuse_origin,
                    langfuse=(
                        settings.langfuse_public_key.get_secret_value(),
                        settings.langfuse_secret_key.get_secret_value(),
                    ),
                ),
                max_queue_size=128,
                max_export_batch_size=32,
                schedule_delay_millis=2000,
                export_timeout_millis=2500,
            )
        )
    meters = MeterProvider(resource=resource, metric_readers=readers)
    _pid, _service = getpid(), service
    _active = Signals(tracer, meters.get_meter("agentforge"), ratio, meters)


def labels(values: Mapping[str, str] | None) -> dict[str, str]:
    return {key: value for key, value in (values or {}).items() if value in LABELS.get(key, ())}


def add(name: str, amount: int | float = 1, attrs: Mapping[str, str] | None = None) -> None:
    if name in COUNTERS and (active := configured()) is not None:
        active.meter.create_counter("agentforge_" + name).add(amount, labels(attrs))


def record(name: str, seconds: float, attrs: Mapping[str, str] | None = None) -> None:
    if name in HISTOGRAMS and (active := configured()) is not None:
        active.meter.create_histogram(
            "agentforge_" + name, explicit_bucket_boundaries_advisory=BUCKETS
        ).record(max(0.0, seconds), labels(attrs))


def gauge(name: str, value: float, attrs: Mapping[str, str] | None = None) -> None:
    if name in GAUGES and (active := configured()) is not None:
        active.meter.create_gauge("agentforge_" + name).set(value, labels(attrs))


def busy(delta: int) -> None:
    if (active := configured()) is not None:
        active.meter.create_up_down_counter("agentforge_worker_busy").add(delta)


def traceparent(trace_id: UUID | None = None) -> str | None:
    context = get_current_span().get_span_context()
    if context.is_valid and (trace_id is None or context.trace_id == trace_id.int):
        return f"00-{context.trace_id:032x}-{context.span_id:016x}-{int(context.trace_flags):02x}"
    return None


def broker_parent(trace_id: UUID, value: object) -> int:
    import re

    if isinstance(value, str) and re.fullmatch(r"00-[0-9a-f]{32}-[0-9a-f]{16}-0[01]", value):
        _, trace, parent, _ = value.split("-")
        if trace == trace_id.hex and (span_id := int(parent, 16)):
            return span_id
    return root_span_id(trace_id)


@contextmanager
def span(
    name: str,
    *,
    trace: UUID | None = None,
    root: bool = False,
    parent: object = None,
    ids: Mapping[str, UUID] | None = None,
) -> Iterator[Span | None]:
    active = configured()
    if active is None or name not in OPERATIONS:
        yield None
        return
    context = None
    current = get_current_span().get_span_context()
    if root:
        context = Context()  # Ignore ambient or incoming context on public requests.
    elif trace is not None and (not current.is_valid or current.trace_id != trace.int):
        sampled = (trace.int & ((1 << 64) - 1)) < round(active.ratio * (1 << 64))
        prior = SpanContext(
            trace_id=trace.int,
            span_id=broker_parent(trace, parent),
            is_remote=True,
            trace_flags=TraceFlags(TraceFlags.SAMPLED if sampled else TraceFlags.DEFAULT),
        )
        context = set_span_in_context(NonRecordingSpan(prior), Context())
    token = ROOT.set(trace if root else None)
    tracer = active.trace.get_tracer("agentforge")
    try:
        # The deterministic root ID is needed for re-entry after a process restart.
        handle = tracer.start_span(
            name,
            context=context,
            kind=SpanKind.SERVER if name == "api.request" else SpanKind.INTERNAL,
            attributes={
                "agentforge." + key: str(value)
                for key, value in (ids or {}).items()
                if key in UUID_FIELDS and isinstance(value, UUID)
            },
        )
    finally:
        ROOT.reset(token)
    from opentelemetry.trace import use_span

    with use_span(handle, end_on_exit=True, record_exception=False, set_status_on_exception=False):
        try:
            yield handle
        except BaseException:
            handle.set_status(Status(StatusCode.ERROR))
            raise


def dependency(name: str, started: float, result: str) -> None:
    attrs = {"operation": name, "result": result}
    add("dependency_calls", attrs=attrs)
    record("dependency_duration_seconds", monotonic() - started, attrs)
    current = get_current_span()
    if result != "ok":
        current.set_status(Status(StatusCode.ERROR))
    valid = labels(attrs)
    if "result" in valid:
        current.set_attribute("agentforge.result", valid["result"])
