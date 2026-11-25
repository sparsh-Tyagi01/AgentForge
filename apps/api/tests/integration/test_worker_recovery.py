import json
import os
import subprocess
import sys
from datetime import timedelta
from uuid import UUID, uuid4

import httpx
import pytest
from app.modules.lifecycle.service import tenant_context
from app.modules.nodes.contracts import Completed
from app.modules.persistence.models import NodeAttempt, NodeRun, OutboxEvent, WorkflowRun
from app.modules.runs import orchestrator, worker
from app.modules.runs.contracts import EXTERNAL_QUEUE, WORKFLOW_QUEUE, Delivery
from app.modules.runs.daemon import dispatch_one, reconcile_one, tick_one
from app.security.egress import PolicyHttpAction
from sqlalchemy import select, update
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session
from test_durable_runs import accept, drain, execute, nodes, published, tick, url
from test_node_sdk import Bytes
from test_workflow_compiler import edge, entry, node
from test_workflow_lifecycle import headers, publish

pytestmark = pytest.mark.integration


def recovery(h, run):
    response = h.client.get(url(h, run) + "/recovery")
    assert response.status_code == 200, response.text
    return response.json()


def replay(h, run, **overrides):
    key = overrides.pop("key", None)
    return h.client.post(
        url(h, run) + "/replay",
        json={"version_id": run["workflow_version_id"], **overrides},
        headers=headers(h, key),
    )


def expire_claim(h, attempt_id, run):
    with Session(h.engine) as db, db.begin():
        tenant_context(db, h.org)
        at = orchestrator.database_now(db)
        db.get(NodeAttempt, attempt_id).lease_expires_at = at - timedelta(seconds=1)
        db.get(WorkflowRun, UUID(run["id"])).next_tick_at = at + timedelta(minutes=1)


def test_process_exit_after_claim_duplicate_and_reconciliation(pg_identity, migration_database):
    h = pg_identity
    _, environment, root = migration_database
    workflow, _ = published(h)
    run = accept(h, workflow)
    (original,) = drain(h)
    script = """
import os
import sys

from sqlalchemy import create_engine

from app.core.config import get_settings
from app.modules.runs.contracts import Delivery
from app.modules.runs.worker import NodeRuntime, execute_delivery

async def crash(self, *_):
    os._exit(73)

NodeRuntime.execute = crash
settings = get_settings()
engine = create_engine(settings.database_url.get_secret_value())
execute_delivery(engine, settings, Delivery.model_validate_json(sys.argv[1]))
"""
    crash = subprocess.run(
        [sys.executable, "-c", script, original.model_dump_json()],
        cwd=root,
        env={**os.environ, **environment, "PYTHONPATH": "apps/api"},
        capture_output=True,
        text=True,
        timeout=20,
    )
    assert crash.returncode == 73, crash.stderr
    attempts = recovery(h, run)["attempts"]
    (first,) = attempts
    assert first["status"] == "RUNNING"
    execute(h, original)
    assert recovery(h, run)["attempts"] == attempts
    attempt_id = UUID(first["id"])
    expire_claim(h, attempt_id, run)
    assert not tick_one(h.engine, h.org)
    assert reconcile_one(h.engine, h.org)
    (replacement,) = drain(h)
    assert replacement.dispatch_id != original.dispatch_id
    with Session(h.engine) as db, db.begin():
        assert not worker.heartbeat(db, original, attempt_id, lease_seconds=12)
        assert not worker.report(db, original, attempt_id, Completed(outputs={"event": {}}))
    execute(h, replacement)
    execute(h, replacement)
    assert tick_one(h.engine, h.org)
    assert h.client.get(url(h, run)).json()["status"] == "COMPLETED"
    assert [item["status"] for item in recovery(h, run)["attempts"]] == ["TIMED_OUT", "COMPLETED"]


def external_run(h):
    h.settings = h.settings.model_copy(
        update={"http_egress_hosts": {h.org: ("reports.example.net",)}}
    )
    h.app.state.identity_settings = h.settings
    graph = entry()
    graph["nodes"].append(node("external", "http.request", url="https://reports.example.net/read"))
    graph["edges"].append(edge("trigger", "event", "external"))
    workflow, _ = published(h, graph)
    run = accept(h, workflow)
    for expected in (WORKFLOW_QUEUE, EXTERNAL_QUEUE):
        deliveries = []

        def publish_intent(event, queue=expected, received=deliveries):
            assert event.routing_queue == queue
            received.append(Delivery.model_validate_json(json.dumps(event.payload)))

        assert dispatch_one(h.engine, h.org, publish_intent)
        (delivery,) = deliveries
        if expected == WORKFLOW_QUEUE:
            execute(h, delivery)
            assert tick_one(h.engine, h.org)
    return workflow, run, delivery


@pytest.mark.parametrize("cancel", [False, True])
def test_interrupted_external_attempt_is_unknown_and_requires_replay_ack(
    pg_identity, cancel, monkeypatch
):
    h = pg_identity
    workflow, run, message = external_run(h)
    if cancel:
        with Session(h.engine) as db, db.begin():
            attempt = worker.claim(db, message, settings=h.settings)
            assert attempt is not None and attempt.rejection is None
        attempt_id = attempt.context.attempt_id
        assert h.client.post(url(h, run) + "/cancel", headers=h.headers).status_code == 202
    else:
        provider_calls = []

        async def successful_read(request):
            provider_calls.append(request)
            return json_response()

        mock_http(monkeypatch, successful_read)

        def database_unavailable(*args):
            raise OperationalError(
                "injected report write", {}, RuntimeError("database unavailable")
            )

        with monkeypatch.context() as patch:
            patch.setattr(worker, "report", database_unavailable)
            with pytest.raises(OperationalError, match="injected report write"):
                execute(h, message)
        assert len(provider_calls) == 1
        attempt_id = UUID(recovery(h, run)["attempts"][0]["id"])
        expire_claim(h, attempt_id, run)
    assert reconcile_one(h.engine, h.org)
    state = recovery(h, run)
    assert state["warnings"] == ["REPLAY_MAY_REPEAT_EXTERNAL_CALLS", "EXTERNAL_OUTCOME_UNKNOWN"]
    assert state["dead_letters"][0]["reason"] == "EXTERNAL_OUTCOME_UNKNOWN"
    assert state["dead_letters"][0]["dispatch_id"] == str(message.dispatch_id)
    assert state["attempts"][0]["status"] == "UNKNOWN"
    assert nodes(h, run)["trigger"]["status"] == "COMPLETED"
    assert h.client.get(url(h, run)).json()["status"] == ("CANCELLED" if cancel else "FAILED")
    assert not drain(h)
    assert not reconcile_one(h.engine, h.org)
    with Session(h.engine) as db, db.begin():
        assert not worker.report(db, message, attempt_id, Completed(outputs={"output": True}))
    assert replay(h, run).status_code == 409
    assert replay(h, run, acknowledge_side_effects="true").status_code == 422
    h.role("viewer")
    assert h.client.get(url(h, run) + "/recovery").status_code == 200
    assert replay(h, run, acknowledge_side_effects=True).status_code == 403
    h.authenticate(h.other)
    assert h.client.get(url(h, run) + "/recovery").status_code == 404
    assert replay(h, run, acknowledge_side_effects=True).status_code == 404
    h.authenticate(h.owner)
    new_version = publish(h, workflow, 2)
    assert new_version.status_code == 201, new_version.text
    assert (
        replay(
            h, run, version_id=new_version.json()["id"], acknowledge_side_effects=True
        ).status_code
        == 409
    )
    key = uuid4()
    first = replay(h, run, acknowledge_side_effects=True, key=key)
    assert first.status_code == 202, first.text
    repeated = replay(h, run, acknowledge_side_effects=True, key=key)
    assert repeated.status_code == 202 and repeated.json() == first.json()
    result = first.json()
    assert result["run"]["id"] != run["id"]
    assert result["run"]["workflow_version_id"] == run["workflow_version_id"]
    assert result["warnings"] == state["warnings"]
    assert recovery(h, result["run"])["replayed_from_run_id"] == run["id"]


def json_response():
    return httpx.Response(
        200, headers={"content-type": "application/json"}, stream=Bytes(b'{"ok": true}')
    )


def mock_http(monkeypatch, handler):
    async def resolver(host):
        assert host == "reports.example.net"
        return ["93.184.216.34"]

    def adapter(hosts):
        return PolicyHttpAction(hosts, resolver=resolver, transport=httpx.MockTransport(handler))

    monkeypatch.setattr("app.modules.runs.worker.PolicyHttpAction", adapter)


def test_http_retry_after_persists_wait_and_retries_read(pg_identity, monkeypatch):
    h = pg_identity
    _, run, message = external_run(h)
    requests = []

    async def handler(request):
        requests.append(request)
        if len(requests) == 1:
            return httpx.Response(429, headers={"Retry-After": "25"})
        return json_response()

    mock_http(monkeypatch, handler)
    execute(h, message)
    assert tick_one(h.engine, h.org)
    assert not drain(h)
    with Session(h.engine) as db, db.begin():
        tenant_context(db, h.org)
        node_row = db.get(NodeRun, message.node_run_id)
        assert node_row.wake_at > orchestrator.database_now(db) + timedelta(seconds=20)
        assert node_row.status == "WAITING"
        node_row.wake_at = orchestrator.database_now(db) - timedelta(seconds=1)
    tick(h, run)
    (retry,) = drain(h)
    assert retry.dispatch_id != message.dispatch_id
    execute(h, retry)
    assert tick_one(h.engine, h.org)
    assert h.client.get(url(h, run)).json()["status"] == "COMPLETED"
    assert len(requests) == 2
    external_attempts = [a for a in recovery(h, run)["attempts"] if a["node_id"] == "external"]
    assert [a["status"] for a in external_attempts] == ["FAILED", "COMPLETED"]


def test_heartbeat_renews_then_cancels_live_task(pg_identity, monkeypatch):
    import asyncio
    from threading import Event, Thread

    h = pg_identity
    h.settings = h.settings.model_copy(
        update={"workflow_heartbeat_seconds": 1, "workflow_lease_seconds": 6}
    )
    workflow, _ = published(h)
    run = accept(h, workflow)
    (delivery,) = drain(h)
    renewed, cancelled = Event(), Event()
    original_heartbeat = worker.heartbeat

    async def wait_for_cancel(*args):
        try:
            await asyncio.sleep(15)
        except asyncio.CancelledError:
            cancelled.set()
            raise
        return Completed(outputs={"event": {}})

    def observe(*args, **kwargs):
        result = original_heartbeat(*args, **kwargs)
        if result:
            renewed.set()
        return result

    monkeypatch.setattr(worker.NodeRuntime, "execute", wait_for_cancel)
    monkeypatch.setattr(worker, "heartbeat", observe)
    thread = Thread(target=execute, args=(h, delivery))
    thread.start()
    try:
        assert renewed.wait(timeout=5)
        # API lock waits for the last heartbeat transaction to finish.
        assert h.client.post(url(h, run) + "/cancel", headers=h.headers).status_code == 202
        assert reconcile_one(h.engine, h.org)
        assert cancelled.wait(timeout=5)
    finally:
        thread.join(timeout=16)
    assert not thread.is_alive()
    (attempt,) = recovery(h, run)["attempts"]
    assert attempt["last_heartbeat_at"] is not None and attempt["status"] == "CANCELLED"


@pytest.mark.parametrize("reason", ["BROKER_EXHAUSTED", "DELIVERY_EXHAUSTED"])
def test_dead_letter_is_durable_and_sanitized(pg_identity, reason):
    h = pg_identity
    workflow, _ = published(h)
    run = accept(h, workflow)
    with Session(h.engine) as db, db.begin():
        tenant_context(db, h.org)
        event = db.scalars(select(OutboxEvent)).one()
        db.get(WorkflowRun, UUID(run["id"])).next_tick_at = orchestrator.database_now(db)
        if reason == "BROKER_EXHAUSTED":
            event.attempts = orchestrator.MAX_BROKER_ATTEMPTS
        else:
            event.published_at = orchestrator.database_now(db) - timedelta(seconds=31)
            db.execute(update(NodeRun).values(dispatch_count=orchestrator.MAX_DISPATCHES))
    assert tick_one(h.engine, h.org)
    assert not reconcile_one(h.engine, h.org)
    assert not tick_one(h.engine, h.org)
    assert not drain(h)
    (letter,) = recovery(h, run)["dead_letters"]
    assert letter["reason"] == reason
    assert set(letter) == {"id", "node_id", "reason", "dispatch_id", "attempt_id", "created_at"}
    assert h.client.get(url(h, run)).json()["status"] == "FAILED"
