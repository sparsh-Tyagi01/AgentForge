import json
from uuid import UUID, uuid4

import pytest
from app.core.observability import runtime
from app.core.observability.snapshot import collect, refresh
from app.modules.runs.contracts import Delivery
from app.modules.runs.daemon import dispatch_one
from app.modules.runs.worker import execute_delivery
from test_durable_runs import published, tick, url
from test_inference import configure, graph, reply, transport
from test_observability import metrics, recording
from test_worker_recovery import json_response, mock_http
from test_workflow_compiler import edge, node
from test_workflow_lifecycle import headers

pytestmark = pytest.mark.integration


def test_trace_crosses_request_dispatch_worker_model_and_tool_without_payloads(
    pg_identity, monkeypatch
):
    h = pg_identity
    configure(h)
    h.settings = h.settings.model_copy(
        update={
            "http_egress_hosts": {h.org: ("reports.example.net",)},
        }
    )
    h.app.state.identity_settings = h.settings
    prompts = transport(monkeypatch, lambda _: reply('{"summary":"Synthetic result."}'))
    mock_http(monkeypatch, lambda _: json_response())
    definition = graph()
    definition["nodes"].append(
        node("external", "http.request", url="https://reports.example.net/read")
    )
    definition["edges"].append(edge("trigger", "event", "external"))
    workflow, version = published(h, definition)
    incoming = uuid4().hex
    payload = "fixture request body that must stay out of telemetry"
    with recording() as (exporter, reader):
        response = h.client.post(
            workflow + "/runs",
            json={"event": {"text": payload}},
            headers={**headers(h), "traceparent": f"00-{incoming}-1111111111111111-01"},
        )
        assert response.status_code == 202, response.text
        run = response.json()
        cid = UUID(response.headers["X-Request-ID"])
        assert cid.hex != incoming
        _, backlog = collect(h.engine)
        assert backlog["workflow", "unpublished"].count == 1

        def publish(event):
            deliver.append(
                (Delivery.model_validate_json(json.dumps(event.payload)), runtime.traceparent())
            )

        for _ in range(5):
            deliver = []
            while dispatch_one(h.engine, h.org, publish):
                pass
            for delivery, traceparent in deliver:
                assert traceparent and cid.hex in traceparent
                execute_delivery(h.engine, h.settings, delivery, broker_trace=traceparent)
            tick(h, run)
        assert h.client.get(url(h, run)).json()["status"] == "COMPLETED"
        assert len(prompts) == 1
        refresh(h.engine)
        cohort = [row for row in exporter.get_finished_spans() if row.context.trace_id == cid.int]
        by_name = {row.name for row in cohort}
        assert {
            "api.request",
            "workflow.admission",
            "workflow.advance",
            "workflow.dispatch",
            "worker.attempt",
            "model.inference",
            "tool.http",
            "security.tool_decision",
        } <= by_name
        dispatches = {row.context.span_id for row in cohort if row.name == "workflow.dispatch"}
        assert all(
            row.parent.span_id in dispatches for row in cohort if row.name == "worker.attempt"
        )
        text = "\n".join(row.to_json() for row in cohort)
        assert run["id"] in text and version in text
        assert payload not in text and "reports.example.net" not in text and incoming not in text
        assert "private-test-virtual-key" not in text and "Synthetic result." not in text
        counters = metrics(reader)
        assert any(
            row.attributes.get("group") == "acceptance"
            for row in counters["agentforge_api_requests"]
        )
        assert counters["agentforge_run_terminal"][0].value == 1
        assert "agentforge_inference_cost_picos" in counters
        assert all(
            "organization_id" not in row.attributes
            for series in counters.values()
            for row in series
        )
