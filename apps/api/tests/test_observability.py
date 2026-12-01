import json
import logging
from contextlib import contextmanager
from uuid import uuid4

import pytest
from app.core.config import Settings
from app.core.logging import JsonFormatter
from app.core.observability import runtime
from app.core.observability.commits import after_commit
from app.core.observability.instrumentation import http, model_usage
from opentelemetry.sdk.metrics import MeterProvider
from opentelemetry.sdk.metrics.export import InMemoryMetricReader
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from opentelemetry.trace import StatusCode
from pydantic import ValidationError
from sqlalchemy import create_engine
from sqlalchemy.orm import Session


@contextmanager
def recording(*, langfuse_only=False):
    output = InMemorySpanExporter()
    reader = InMemoryMetricReader()
    trace = TracerProvider(
        id_generator=runtime.WorkflowIds(),
        resource=Resource({"service.name": "test-sre"}),
        shutdown_on_exit=False,
    )
    processor = (
        runtime.ModelSpanProcessor(output, schedule_delay_millis=50)
        if langfuse_only
        else SimpleSpanProcessor(output)
    )
    trace.add_span_processor(processor)
    meter = MeterProvider(metric_readers=[reader], shutdown_on_exit=False)
    value = runtime.Signals(trace, meter.get_meter("tests"), metrics_provider=meter)
    token = runtime.OVERRIDE.set(value)
    try:
        yield output, reader
    finally:
        runtime.OVERRIDE.reset(token)
        trace.shutdown()
        meter.shutdown()


def metrics(reader):
    data = reader.get_metrics_data()
    if data is None:
        return {}
    return {
        metric.name: metric.data.data_points
        for resource in data.resource_metrics
        for scope in resource.scope_metrics
        for metric in scope.metrics
    }


def test_trace_only_uses_server_correlation_and_logs_no_untrusted_exception():
    root, foreign = uuid4(), uuid4()
    with recording() as (exporter, _):
        with runtime.span("api.request", trace=root, root=True):
            parent = runtime.traceparent(root)
            record = logging.LogRecord(
                "agentforge", logging.WARNING, __file__, 1, "value=%s", ("unsafe token",), None
            )
            payload = JsonFormatter().format(record)
            assert json.loads(payload)["trace_id"] == root.hex
            assert "unsafe token" not in payload
        with pytest.raises(ValueError, match="secret"):
            with runtime.span(
                "worker.attempt",
                trace=root,
                parent=parent,
                ids={"run_id": foreign, "untrusted": foreign},
            ):
                raise ValueError("secret")
        with runtime.span("workflow.advance", trace=foreign, parent=parent):
            pass
        api, worker, other = exporter.get_finished_spans()
        assert api.context.trace_id == worker.context.trace_id == root.int
        assert worker.parent.span_id == api.context.span_id
        assert worker.status.status_code == StatusCode.ERROR
        assert not worker.events and "secret" not in worker.to_json()
        assert "untrusted" not in worker.attributes
        assert other.context.trace_id == foreign.int
        assert other.parent.span_id == runtime.root_span_id(foreign)


def test_only_model_metadata_is_routed_to_langfuse():
    root = uuid4()
    with recording(langfuse_only=True) as (exporter, reader):
        with runtime.span("api.request", trace=root, root=True, ids={"organization_id": root}):
            with runtime.span("tool.http"):
                pass
            with runtime.span("model.inference"):
                model_usage(
                    "private-deployment-label", input_tokens=10, output_tokens=2, embedding=False
                )
        exporter_trace = runtime.configured().trace
        assert exporter_trace.force_flush(1000)
        (model,) = exporter.get_finished_spans()
        assert model.name == "model.inference"
        assert model.context.trace_id == root.int
        assert model.attributes["gen_ai.usage.input_tokens"] == 10
        assert "private-deployment-label" not in model.to_json()
        assert "organization_id" not in model.to_json() and not model.events
        assert len(metrics(reader)["agentforge_provider_tokens"]) == 2


@pytest.mark.parametrize(
    "origin",
    [
        "https://collector.example.net/path",
        "https://u:p@collector.example.net",
        "https://collector.example.net/?s=secret",
        "http://collector.example.net",
        "https://collector.example.net:0",
    ],
)
def test_telemetry_destination_rejects_ambiguous_or_insecure_origins(origin):
    with pytest.raises(ValidationError):
        Settings(environment="production", database_url="db", redis_url="redis", otlp_origin=origin)


def test_metric_labels_are_bounded_and_rollback_does_not_emit_terminal_run():
    engine = create_engine("sqlite://")
    with recording() as (_, reader):
        with runtime.span("api.request", trace=uuid4(), root=True) as handle:
            http(handle, "/never-a-route-label/secret", 429, 0.0)
        runtime.add("api_requests", attrs={"group": "api", "tenant": "private"})
        with Session(engine) as db:
            with pytest.raises(RuntimeError), db.begin():
                after_commit(db, "run_terminal", {"status": "FAILED"}, seconds=10)
                raise RuntimeError
            with db.begin():
                after_commit(db, "run_terminal", {"status": "COMPLETED"}, seconds=0.5)
        results = metrics(reader)
        assert all(
            "secret" not in str(row.attributes) and "tenant" not in row.attributes
            for row in results["agentforge_api_requests"]
        )
        (committed,) = results["agentforge_run_terminal"]
        assert committed.value == 1 and committed.attributes["status"] == "COMPLETED"
        (duration,) = results["agentforge_run_duration_seconds"]
        assert duration.count == 1
    engine.dispose()


def test_langfuse_otlp_wire_auth_scope_and_no_redirect(monkeypatch):
    from io import BytesIO

    from opentelemetry.proto.collector.trace.v1.trace_service_pb2 import ExportTraceServiceRequest
    from opentelemetry.sdk.trace.export import BatchSpanProcessor
    from requests import Response
    from requests.adapters import BaseAdapter

    requests = []

    class Endpoint(BaseAdapter):
        def send(self, request, **kwargs):
            requests.append(request)
            response = Response()
            response.status_code = 307 if len(requests) == 2 else 200
            response.url = request.url
            response.headers["Location"] = "https://redirect.example.net/collector"
            response.raw = BytesIO()
            response.request = request
            return response

        def close(self):
            return None

    session = runtime.private_session()
    session.mount("https://", Endpoint())
    monkeypatch.setattr(runtime, "private_session", lambda: session)
    endpoint = runtime.trace_exporter(
        "https://fuse.example.net", langfuse=("fixture-public-key", "fixture-private-key")
    )
    provider = TracerProvider(shutdown_on_exit=False)
    provider.add_span_processor(BatchSpanProcessor(endpoint))
    tracer = provider.get_tracer("test")
    try:
        with tracer.start_as_current_span("model.inference") as handle:
            handle.set_attribute("gen_ai.usage.input_tokens", 15)
        assert provider.force_flush(3000)
        (first,) = requests
        assert first.url == "https://fuse.example.net/api/public/otel/v1/traces"
        assert first.headers["Authorization"].startswith("Basic ")
        assert first.headers["x-langfuse-ingestion-version"] == "4"
        wire = ExportTraceServiceRequest.FromString(first.body)
        span = wire.resource_spans[0].scope_spans[0].spans[0]
        assert span.name == "model.inference"
        assert [value.key for value in span.attributes] == ["gen_ai.usage.input_tokens"]
        with tracer.start_as_current_span("model.inference"):
            pass
        assert provider.force_flush(3000)
        assert len(requests) == 2
        assert all(row.url == first.url for row in requests)
    finally:
        provider.shutdown()
