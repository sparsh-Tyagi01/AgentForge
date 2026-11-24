import asyncio
import json
from concurrent.futures import ThreadPoolExecutor
from uuid import UUID, uuid4

import pytest
from app.modules.debugger.stream import Subscription, events
from app.modules.identity.models import UserSession
from app.modules.lifecycle.service import tenant_context
from app.modules.persistence.models import RunDebugArtifact, RunTimelineEvent
from app.modules.runs.orchestrator import database_now
from sqlalchemy import func, select
from sqlalchemy.orm import Session
from test_durable_runs import accept, drain, execute, published, tick, url
from test_workflow_compiler import edge, entry, node
from test_workflow_lifecycle import headers

pytestmark = pytest.mark.integration


def timeline(h, run, **params):
    response = h.client.get(url(h, run) + "/timeline", params=params)
    assert response.status_code == 200, response.text
    return response.json()


def event_ids(data):
    return [line.removeprefix("id: ") for line in data.splitlines() if line.startswith("id: ")]


def test_timeline_parallel_order_sse_resume_and_redacted_artifacts(pg_identity, monkeypatch):
    h = pg_identity
    graph = entry()
    graph["nodes"] += [
        node("PrivateCustomerNode123", "data.constant", value={"personal": "output@example.test"}),
        node("second", "data.constant", value="private output"),
    ]
    graph["edges"] = [
        edge("trigger", "event", "PrivateCustomerNode123"),
        edge("trigger", "event", "second"),
    ]
    workflow, _ = published(h, graph)
    response = h.client.post(
        workflow + "/runs",
        json={"event": {"email": "customer@example.test", "phone": "1234567890"}},
        headers=headers(h),
    )
    assert response.status_code == 202, response.text
    run = response.json()
    (initial,) = drain(h)
    execute(h, initial)
    tick(h, run)
    parallel = drain(h)
    assert len(parallel) == 2
    with ThreadPoolExecutor(2) as pool:
        list(pool.map(lambda delivery: execute(h, delivery), parallel))
    tick(h, run)
    assert h.client.get(url(h, run)).json()["status"] == "COMPLETED"
    data = timeline(h, run)
    ids = [event["id"] for event in data["events"]]
    assert len(ids) >= 15 and len(set(ids)) == len(ids)
    assert [int(value.split(":")[-1]) for value in ids] == list(range(1, len(ids) + 1))
    assert data["events"][0]["kind"] == "run.status"
    assert data["events"][-1]["status"] == "COMPLETED"
    assert {event["correlation_id"] for event in data["events"]} == {
        response.headers["x-request-id"]
    }
    assert {event["workflow_version_id"] for event in data["events"]} == {
        run["workflow_version_id"]
    }
    assert data["terminal"] and not data["has_more"]
    for value in ("PrivateCustomerNode123", "@example.test", "1234567890", "private output"):
        assert value not in json.dumps(data)

    first = timeline(h, run, limit=3)
    assert first["has_more"] and first["next_cursor"] == ids[2]
    selected = timeline(h, run, cursor=first["next_cursor"])
    assert [item["id"] for item in selected["events"]] == ids[3:]
    node_events = timeline(h, run, node_id="PrivateCustomerNode123")["events"]
    assert len({item["node_run_id"] for item in node_events}) == 1
    artifacts = [item for item in node_events if item["artifact_id"]]
    assert len(artifacts) == 2
    for item in artifacts:
        detail = h.client.get(url(h, run) + f"/artifacts/{item['artifact_id']}")
        assert detail.status_code == 200
        assert detail.json()["redacted"] is True
        assert set(detail.json()) == {
            "id",
            "run_id",
            "correlation_id",
            "node_run_id",
            "attempt_id",
            "kind",
            "field_count",
            "size_bucket",
            "redacted",
        }
        assert "example.test" not in detail.text

    monkeypatch.setattr("app.modules.debugger.stream.BATCH", 2)
    endpoint = url(h, run) + "/events"
    sse = h.client.get(endpoint, params={"cursor": ids[0]}, headers={"Last-Event-ID": ids[2]})
    assert sse.status_code == 200
    assert sse.headers["content-type"].startswith("text/event-stream")
    assert sse.headers["x-accel-buffering"] == "no"
    assert "no-transform" in sse.headers["cache-control"]
    assert event_ids(sse.text) == ids[3:]
    assert "event: stream.end" in sse.text and "example.test" not in sse.text
    assert h.client.get(endpoint, headers={"Last-Event-ID": ids[-1]}).status_code == 204
    assert (
        h.client.get(endpoint, headers={"Last-Event-ID": f"v1:{run['id']}:900"}).status_code == 409
    )
    assert h.client.get(endpoint, params={"cursor": f"v1:{uuid4()}:1"}).status_code == 409
    assert h.client.get(endpoint, params={"cursor": "malformed"}).status_code == 409
    assert h.client.get(endpoint, params={"cursor": "x" * 65}).status_code == 422

    other = accept(h, workflow)
    aid = artifacts[0]["artifact_id"]
    assert h.client.get(url(h, other) + f"/artifacts/{aid}").status_code == 404
    assert h.client.get(url(h, run) + "/timeline", params={"node_id": "Unknown"}).status_code == 404
    h.authenticate(h.other)
    for suffix in ("/events", "/timeline", f"/artifacts/{aid}"):
        assert h.client.get(url(h, run) + suffix).status_code == 404
        foreign = url(h, run).replace(str(h.org), str(h.foreign_org))
        assert h.client.get(foreign + suffix).status_code == 404


def test_timeline_rolls_back_and_redacts_structured_error_reason(pg_identity, monkeypatch):
    from app.modules.runs import orchestrator

    h = pg_identity
    graph = entry()
    graph["nodes"].append(node("fail", "control.fail", code="PRIVATE_CUSTOMER_123"))
    graph["edges"].append(edge("trigger", "event", "fail"))
    workflow, _ = published(h, graph)
    original = orchestrator.queue

    def rollback(db, *args, **kwargs):
        original(db, *args, **kwargs)
        db.flush()
        raise RuntimeError("injected")

    with monkeypatch.context() as patch:
        patch.setattr(orchestrator, "queue", rollback)
        response = h.client.post(workflow + "/runs", json={}, headers=headers(h))
        assert response.status_code == 500
    with Session(h.engine) as db:
        tenant_context(db, h.org)
        assert db.scalar(select(func.count()).select_from(RunTimelineEvent)) == 0
        assert db.scalar(select(func.count()).select_from(RunDebugArtifact)) == 0

    run = accept(h, workflow)
    for _ in range(2):
        (delivery,) = drain(h)
        execute(h, delivery)
        tick(h, run)
    data = timeline(h, run)
    errors = [item["error"] for item in data["events"] if item["error"]]
    assert errors == [{"code": "NODE_FAILED"}]
    assert "PRIVATE_CUSTOMER" not in json.dumps(data)


def test_active_stream_rechecks_session_and_resumes_from_persisted_cursor(pg_identity, monkeypatch):
    h = pg_identity
    workflow, _ = published(h)
    run = accept(h, workflow)
    first = timeline(h, run)["events"][0]["id"]
    subscription = Subscription(h.org, UUID(run["id"]), h.owner, h.session_id)
    monkeypatch.setattr("app.modules.debugger.stream.BATCH", 1)

    def revoke():
        with Session(h.engine) as db, db.begin():
            db.get(UserSession, h.session_id).revoked_at = database_now(db)

    async def poll():
        stream = events(h.engine, subscription, 1)
        assert (await anext(stream)).startswith("retry:")
        frame = await anext(stream)
        assert event_ids(frame)[0] != first
        await asyncio.to_thread(revoke)
        failure = await anext(stream)
        assert "ACCESS_REVOKED" in failure and not event_ids(failure)
        with pytest.raises(StopAsyncIteration):
            await anext(stream)

    asyncio.run(poll())
    assert h.client.get(url(h, run) + "/events").status_code == 401
