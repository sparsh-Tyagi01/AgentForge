import json
import subprocess
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from uuid import UUID, uuid4

import pytest
from app.modules.identity.models import IdentityAudit, Membership
from app.modules.lifecycle.service import tenant_context
from app.modules.nodes.contracts import Completed
from app.modules.persistence.models import (
    IdempotencyRecord,
    NodeAttempt,
    NodeRun,
    OutboxEvent,
    WorkflowRun,
)
from app.modules.runs import orchestrator
from app.modules.runs.contracts import Delivery
from app.modules.runs.daemon import dispatch_one, tick_one
from app.modules.runs.worker import claim, execute_delivery, report
from sqlalchemy import func, select, update
from sqlalchemy.orm import Session
from test_workflow_compiler import branched, edge, entry, node
from test_workflow_lifecycle import base, create, headers, publish

pytestmark = pytest.mark.integration


def published(h, graph=None):
    workflow = base(h.org) + "/" + create(h, graph)["id"]
    version = publish(h, workflow, 1)
    assert version.status_code == 201, version.text
    return workflow, version.json()["id"]


def accept(h, workflow, body=None, key=None):
    result = h.client.post(workflow + "/runs", json=body or {}, headers=headers(h, key))
    assert result.status_code == 202, result.text
    return result.json()


def url(h, run):
    return f"/api/v1/organizations/{h.org}/runs/{run['id']}"


def nodes(h, run):
    response = h.client.get(url(h, run), params={"include_outputs": True})
    assert response.status_code == 200, response.text
    return {item["node_id"]: item for item in response.json()["nodes"]}


def drain(h):
    deliveries = []

    def publisher(event):
        deliveries.append(Delivery.model_validate_json(json.dumps(event.payload)))

    while dispatch_one(h.engine, h.org, publisher):
        pass
    return deliveries


def execute(h, delivery):
    execute_delivery(h.engine, h.settings, delivery)


def tick(h, run, *, future=timedelta()):
    with Session(h.engine) as db, db.begin():
        tenant_context(db, h.org)
        row = orchestrator.lock_run(db, h.org, UUID(run["id"]))
        assert row is not None
        orchestrator.advance(db, row, at=orchestrator.database_now(db) + future)


def test_sequential_and_parallel_dag_with_join(pg_identity):
    h = pg_identity
    graph = entry()
    graph["nodes"] += [
        node("left", "data.constant", value=10),
        node("right", "data.constant", value=20),
        node("join", "logic.merge", mode="all_active"),
    ]
    graph["edges"] = [
        edge("trigger", "event", "left"),
        edge("trigger", "event", "right"),
        edge("left", "output", "join", "items"),
        edge("right", "output", "join", "items"),
    ]
    workflow, version = published(h, graph)
    run = accept(h, workflow)
    assert run["workflow_version_id"] == version
    assert drain(h)  # simulate a publisher restart after broker acceptance
    with Session(h.engine) as db, db.begin():
        tenant_context(db, h.org)
        intent = db.scalars(select(OutboxEvent)).one()
        first = Delivery.model_validate_json(json.dumps(intent.payload))
        assert intent.published_at is not None
    execute(h, first)
    assert nodes(h, run)["trigger"]["status"] == "RUNNING"
    assert nodes(h, run)["left"]["status"] == "PENDING"
    assert tick_one(h.engine, h.org)
    assert nodes(h, run)["left"]["status"] == nodes(h, run)["right"]["status"] == "QUEUED"
    left, right = drain(h)
    execute(h, right)
    assert tick_one(h.engine, h.org)
    assert not drain(h)
    assert nodes(h, run)["join"]["status"] == "PENDING"
    execute(h, left)
    assert tick_one(h.engine, h.org)
    (join,) = drain(h)
    execute(h, join)
    assert tick_one(h.engine, h.org)
    assert nodes(h, run)["join"]["outputs"] == {"output": [10, 20]}
    assert h.client.get(url(h, run)).json()["status"] == "COMPLETED"
    assert h.client.get(url(h, run)).json()["nodes"][0]["outputs"] == {}
    assert not tick_one(h.engine, h.org)


@pytest.mark.parametrize("mode", ["all_active", "any_success"])
def test_branch_skip_and_delay_resume_after_commits(pg_identity, mode):
    h = pg_identity
    graph = branched(mode)
    graph["nodes"] = [item for item in graph["nodes"] if item["id"] != "recover"]
    graph["edges"] = [item for item in graph["edges"] if item["target"] != "recover"]
    workflow, _ = published(h, graph)
    run = accept(h, workflow, {"event": {"enabled": True}})
    for _ in range(4):
        (delivery,) = drain(h)
        execute(h, delivery)
        assert tick_one(h.engine, h.org)
    state = nodes(h, run)
    assert state["left"]["status"] == "WAITING"
    assert state["right"]["status"] == "SKIPPED"
    assert h.client.get(url(h, run)).json()["status"] == "WAITING"
    # Move the wait into the past to exercise resumption without wall-clock sleeps.
    with Session(h.engine) as db, db.begin():
        tenant_context(db, h.org)
        at = orchestrator.database_now(db) - timedelta(seconds=1)
        db.execute(
            update(NodeRun)
            .where(NodeRun.id == delivery.node_run_id)
            .values(wake_at=at, resume_at=at)
        )
    tick(h, run)
    (resume,) = drain(h)
    execute(h, resume)
    assert tick_one(h.engine, h.org)
    (join,) = drain(h)
    execute(h, join)
    assert tick_one(h.engine, h.org)
    assert nodes(h, run)["join"]["outputs"] == {"output": [{"enabled": True}]}
    assert h.client.get(url(h, run)).json()["status"] == "COMPLETED"


def test_broker_failure_duplicate_claim_lease_and_stale_report(pg_identity):
    h = pg_identity
    workflow, _ = published(h)
    run = accept(h, workflow)

    def unavailable(event):
        raise ConnectionError("redis credentials must not appear in persisted errors")

    assert dispatch_one(h.engine, h.org, unavailable)
    with Session(h.engine) as db, db.begin():
        tenant_context(db, h.org)
        intent = db.scalars(select(OutboxEvent)).one()
        assert intent.published_at is None and intent.attempts == 1
        assert intent.last_error_code == "BROKER_UNAVAILABLE"
        intent.available_at = orchestrator.database_now(db)
    (original,) = drain(h)

    def attempt():
        with Session(h.engine) as db, db.begin():
            return claim(db, original)

    with ThreadPoolExecutor(2) as workers:
        results = list(workers.map(lambda _: attempt(), range(2)))
    (first,) = [item for item in results if item is not None]
    assert first.rejection is None
    with Session(h.engine) as db, db.begin():
        tenant_context(db, h.org)
        db.get(NodeAttempt, first.context.attempt_id).lease_expires_at = orchestrator.database_now(
            db
        ) - timedelta(seconds=1)
    tick(h, run)
    (replacement,) = drain(h)
    assert replacement.dispatch_id != original.dispatch_id
    assert attempt() is None
    with Session(h.engine) as db, db.begin():
        assert not report(db, original, first.context.attempt_id, Completed(outputs={"event": {}}))
    execute(h, replacement)
    assert tick_one(h.engine, h.org)
    execute(h, replacement)
    assert h.client.get(url(h, run)).json()["status"] == "COMPLETED"
    with Session(h.engine) as db:
        tenant_context(db, h.org)
        attempts = db.scalars(select(NodeAttempt).order_by(NodeAttempt.attempt_no)).all()
        assert [(item.status, item.fencing_token) for item in attempts] == [
            ("TIMED_OUT", 1),
            ("COMPLETED", 2),
        ]


def test_unclaimed_delivery_is_reissued(pg_identity):
    h = pg_identity
    workflow, _ = published(h)
    run = accept(h, workflow)
    (original,) = drain(h)
    tick(h, run, future=timedelta(seconds=31))
    with Session(h.engine) as db, db.begin():
        tenant_context(db, h.org)
        event = db.scalar(select(OutboxEvent).where(OutboxEvent.published_at.is_(None)))
        assert event is not None
        event.available_at = orchestrator.database_now(db)
    (replacement,) = drain(h)
    execute(h, original)
    assert nodes(h, run)["trigger"]["status"] == "QUEUED"
    execute(h, replacement)
    assert tick_one(h.engine, h.org)
    assert h.client.get(url(h, run)).json()["status"] == "COMPLETED"


def test_exception_rolls_back_admission_and_outbox(pg_identity, monkeypatch):
    h = pg_identity
    workflow, _ = published(h)
    key = uuid4()
    original = orchestrator.queue

    def fail_after_flush(*args, **kwargs):
        original(*args, **kwargs)
        args[0].flush()
        raise RuntimeError("injected crash before commit")

    monkeypatch.setattr(orchestrator, "queue", fail_after_flush)
    response = h.client.post(workflow + "/runs", json={}, headers=headers(h, key))
    assert response.status_code == 500
    assert "injected" not in response.text
    with Session(h.engine) as db:
        tenant_context(db, h.org)
        for table in (WorkflowRun, NodeRun, OutboxEvent, NodeAttempt):
            assert db.scalar(select(func.count()).select_from(table)) == 0
        assert not db.scalar(select(IdempotencyRecord.id).where(IdempotencyRecord.key == str(key)))
        assert not db.scalar(select(IdentityAudit.id).where(IdentityAudit.action == "run.accepted"))
    monkeypatch.setattr(orchestrator, "queue", original)
    run = accept(h, workflow, key=key)
    assert accept(h, workflow, key=key)["id"] == run["id"]
    (delivery,) = drain(h)
    execute(h, delivery)
    assert tick_one(h.engine, h.org)


def test_tenant_roles_version_pin_cancel_and_revocation(pg_identity):
    h = pg_identity
    workflow, version = published(h)
    key = uuid4()
    run = accept(h, workflow, {"version_id": version}, key)
    assert h.client.post(workflow + "/runs", json={}, headers=headers(h, key)).status_code == 409
    second = publish(h, workflow, 2)
    assert second.status_code == 201, second.text
    assert accept(h, workflow, {"version_id": version}, key)["workflow_version_id"] == version
    assert accept(h, workflow)["workflow_version_id"] == second.json()["id"]
    assert (
        h.client.post(
            workflow + "/runs", json={"version_id": str(uuid4())}, headers=headers(h)
        ).status_code
        == 404
    )
    assert (
        h.client.post(
            workflow + "/runs", json={"event": {"api_key": "do-not-store"}}, headers=headers(h)
        ).status_code
        == 422
    )
    foreign_url = url(h, run).replace(str(h.org), str(h.foreign_org))
    assert h.client.get(foreign_url).status_code == 404
    h.authenticate(h.other)
    assert h.client.get(url(h, run)).status_code == 404
    assert h.client.get(foreign_url).status_code == 404
    assert h.client.post(foreign_url + "/cancel", headers=h.headers).status_code == 404
    h.role("viewer")
    assert h.client.get(url(h, run)).status_code == 200
    assert h.client.post(workflow + "/runs", json={}, headers=headers(h)).status_code == 403
    with Session(h.engine) as db, db.begin():
        db.execute(
            update(Membership)
            .where(Membership.organization_id == h.org, Membership.user_id == h.target)
            .values(role="editor")
        )
    assert h.client.post(url(h, run) + "/cancel", headers=h.headers).status_code == 403
    editor_run = accept(h, workflow)
    with Session(h.engine) as db, db.begin():
        db.execute(
            update(Membership)
            .where(Membership.organization_id == h.org, Membership.user_id == h.target)
            .values(role="viewer")
        )
    for delivery in drain(h):
        if str(delivery.run_id) == editor_run["id"]:
            execute(h, delivery)
    tick(h, editor_run)
    assert nodes(h, editor_run)["trigger"]["outputs"]["error"]["code"] == "UNAUTHORIZED"
    h.authenticate(h.owner)
    assert h.client.post(url(h, run) + "/cancel", headers=h.headers).status_code == 202
    tick(h, run)
    assert h.client.get(url(h, run)).json()["status"] == "CANCELLED"


def test_active_run_blocks_schema_rollback(pg_identity, migration_database):
    h = pg_identity
    _, env, root = migration_database
    workflow, _ = published(h)
    run = accept(h, workflow)
    command = ["alembic", "-c", "apps/api/alembic.ini", "downgrade", "0004_persistence"]

    def downgrade():
        return subprocess.run(
            command, cwd=root, env=env, capture_output=True, text=True, timeout=30
        )

    failed = downgrade()
    assert failed.returncode != 0 and "active orchestration runs" in failed.stderr
    assert h.client.post(url(h, run) + "/cancel", headers=h.headers).status_code == 202
    tick(h, run)
    result = downgrade()
    assert result.returncode == 0, result.stderr
    upgraded = subprocess.run(
        ["alembic", "-c", "apps/api/alembic.ini", "upgrade", "head"],
        cwd=root,
        env=env,
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert upgraded.returncode == 0, upgraded.stderr
    assert h.client.get(url(h, run)).json()["status"] == "CANCELLED"


def test_parallel_limit_and_error_route(pg_identity):
    h = pg_identity
    graph = entry()
    graph["settings"] = {"max_parallel_nodes": 1}
    graph["nodes"] += [
        node("first", "control.fail", code="DEMO_FAILURE"),
        node("other", "data.constant", value="independent"),
        node("recover", "control.error"),
    ]
    graph["edges"] = [
        edge("trigger", "event", "first"),
        edge("trigger", "event", "other"),
        edge("first", "error", "recover"),
    ]
    workflow, _ = published(h, graph)
    run = accept(h, workflow)
    for _ in range(4):
        (delivery,) = drain(h)
        execute(h, delivery)
        assert tick_one(h.engine, h.org)
    result = nodes(h, run)
    assert result["first"]["status"] == "FAILED"
    assert result["other"]["outputs"] == {"output": "independent"}
    assert result["recover"]["outputs"]["output"]["reason_code"] == "DEMO_FAILURE"
    assert h.client.get(url(h, run)).json()["status"] == "FAILED"


def test_live_redis_celery_delivery(pg_identity, monkeypatch):
    from time import monotonic, sleep

    from app.modules.runs.contracts import TASK_NAME
    from app.workers import celery_app as module
    from celery.contrib.testing.worker import start_worker

    h = pg_identity
    workflow, _ = published(h)
    run = accept(h, workflow)
    queue = f"workflow-test-{uuid4()}"
    monkeypatch.setattr(module, "workflow_engine", lambda: h.engine)
    worker = module.celery_app

    def publish_message(event):
        worker.send_task(
            TASK_NAME, kwargs={"payload": event.payload}, queue=queue, task_id=str(event.id)
        )

    with start_worker(worker, queues=[queue], perform_ping_check=False, pool="solo"):
        assert dispatch_one(h.engine, h.org, publish_message)
        deadline = monotonic() + 10
        while monotonic() < deadline:
            tick_one(h.engine, h.org)
            if h.client.get(url(h, run)).json()["status"] == "COMPLETED":
                break
            sleep(0.05)
        else:
            pytest.fail("Redis delivery did not produce a durable completion")


def test_downstream_queue_rollback_keeps_worker_result_and_wakeup(pg_identity, monkeypatch):
    h = pg_identity
    graph = entry()
    graph["nodes"].append(node("second", "data.constant", value=42))
    graph["edges"].append(edge("trigger", "event", "second"))
    workflow, _ = published(h, graph)
    run = accept(h, workflow)
    (delivery,) = drain(h)
    execute(h, delivery)
    original = orchestrator.queue

    def fail_after_flush(db, *args, **kwargs):
        original(db, *args, **kwargs)
        db.flush()
        raise RuntimeError("injected crash before commit")

    with monkeypatch.context() as patch:
        patch.setattr(orchestrator, "queue", fail_after_flush)
        with pytest.raises(RuntimeError, match="injected crash"):
            tick_one(h.engine, h.org)
    state = nodes(h, run)
    assert state["trigger"]["status"] == "RUNNING"
    assert state["second"]["status"] == "PENDING"
    assert not drain(h)
    assert tick_one(h.engine, h.org)
    (second,) = drain(h)
    execute(h, second)
    assert tick_one(h.engine, h.org)
    assert h.client.get(url(h, run)).json()["status"] == "COMPLETED"


@pytest.mark.parametrize(("exhausted", "status"), [(True, "FAILED"), (False, "TIMED_OUT")])
def test_prolonged_broker_outage_or_deadline_settles_run(pg_identity, exhausted, status):
    h = pg_identity
    workflow, _ = published(h)
    run = accept(h, workflow)
    if exhausted:
        with Session(h.engine) as db, db.begin():
            tenant_context(db, h.org)
            intent = db.scalars(select(OutboxEvent)).one()
            intent.attempts = orchestrator.MAX_BROKER_ATTEMPTS
        tick(h, run)
    else:
        tick(h, run, future=timedelta(hours=1))
    assert h.client.get(url(h, run)).json()["status"] == status
    assert nodes(h, run)["trigger"]["status"] == "CANCELLED"
    assert not drain(h)
    assert not tick_one(h.engine, h.org)


def test_identity_mutation_lock_allows_node_claim_foreign_key(pg_identity):
    from app.security.identity import Principal, authorize
    from sqlalchemy import text

    h = pg_identity
    workflow, _ = published(h)
    accept(h, workflow)
    (delivery,) = drain(h)
    actor = Principal(kind="user", id=h.owner)
    with Session(h.engine) as membership_transaction, membership_transaction.begin():
        assert (
            authorize(membership_transaction, actor, h.org, "members:write", lock=True) == "owner"
        )
        with Session(h.engine) as worker_transaction, worker_transaction.begin():
            worker_transaction.execute(text("SET LOCAL lock_timeout = '300ms'"))
            assert claim(worker_transaction, delivery) is not None
