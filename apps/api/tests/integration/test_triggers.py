import hmac
import subprocess
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from hashlib import sha256
from uuid import UUID, uuid4

import pytest
from app.modules.identity.models import User
from app.modules.lifecycle.service import tenant_context
from app.modules.persistence.models import OutboxEvent, Trigger, TriggerEvent, WorkflowRun
from app.modules.runs.orchestrator import database_now
from app.modules.triggers.scheduler import fire_one
from pydantic import SecretStr
from sqlalchemy import func, select
from sqlalchemy.orm import Session
from test_durable_runs import drain, execute, nodes, published, tick
from test_workflow_compiler import entry
from test_workflow_lifecycle import headers

pytestmark = pytest.mark.integration
KEY = "a" * 48


def root(h):
    return f"/api/v1/organizations/{h.org}/triggers"


def setup(h, kind, **config):
    document = entry()
    document["nodes"][0]["type"] = f"{kind}.trigger"
    workflow, version = published(h, document)
    payload = {"type": kind, "version_id": version, "enabled": True, **config}
    if kind == "webhook":
        h.settings = h.settings.model_copy(
            update={"webhook_keys": {h.org: {"primary": SecretStr(KEY)}}}
        )
        h.app.state.identity_settings = h.settings
        payload["key_id"] = "primary"
    response = h.client.post(workflow + "/triggers", headers=h.headers, json=payload)
    assert response.status_code == 201, response.text
    repeated = h.client.post(workflow + "/triggers", headers=h.headers, json=payload)
    assert repeated.status_code == 201 and repeated.json() == response.json()
    return workflow, response.json()


def signature(h, trigger, raw, event="evt-1", *, offset=0, org=None):
    organization = org or h.org
    timestamp = str(int(datetime.now(UTC).timestamp()) + offset)
    prefix = f"agentforge.webhook.v1\n{organization}\n{trigger['id']}\n{timestamp}\n{event}\n"
    return {
        "content-type": "application/json",
        "X-AgentForge-Timestamp": timestamp,
        "X-AgentForge-Event-ID": event,
        "X-AgentForge-Signature": "v1="
        + hmac.new(KEY.encode(), prefix.encode() + raw, sha256).hexdigest(),
    }


def hook(h, trigger, raw=b'{"task":"go"}', *, event="evt-1", **kwargs):
    return h.client.post(
        f"/api/v1/hooks/{h.org}/{trigger['id']}",
        headers=signature(h, trigger, raw, event, **kwargs),
        content=raw,
    )


def test_signed_webhook_is_durable_deduplicated_and_executes(pg_identity):
    h = pg_identity
    _, trigger = setup(h, "webhook")
    with ThreadPoolExecutor(2) as pool:
        first, second = list(pool.map(lambda _: hook(h, trigger), range(2)))
    assert first.status_code == second.status_code == 202
    assert first.json() == second.json()
    assert hook(h, trigger, b'{"task":"different"}').status_code == 409
    with Session(h.engine) as db:
        tenant_context(db, h.org)
        row = db.scalars(select(TriggerEvent)).one()
        assert row.event_key == sha256(b"evt-1").hexdigest()
        run = db.get(WorkflowRun, row.run_id)
        assert run.workflow_version_id == UUID(trigger["version_id"])
        assert db.scalar(select(func.count()).select_from(OutboxEvent)) == 1
    (delivery,) = drain(h)
    execute(h, delivery)
    reference = {"id": first.json()["run_id"]}
    tick(h, reference)
    assert nodes(h, reference)["trigger"]["outputs"] == {"event": {"task": "go"}}


def test_invalid_webhook_signatures_payloads_and_tenant_binding(pg_identity):
    h = pg_identity
    _, trigger = setup(h, "webhook")
    endpoint = f"/api/v1/hooks/{h.org}/{trigger['id']}"
    raw = b'{"go":1}'
    correct = signature(h, trigger, raw)
    assert (
        h.client.post(
            endpoint, content=raw, headers={"content-type": "application/json"}
        ).status_code
        == 401
    )
    assert h.client.post(endpoint, content=raw + b" ", headers=correct).status_code == 401
    assert hook(h, trigger, offset=-310).status_code == 401
    assert hook(h, trigger, offset=310).status_code == 401
    assert hook(h, trigger, org=h.foreign_org).status_code == 401
    assert (
        h.client.post(
            endpoint, content=raw, headers={**correct, "X-AgentForge-Event-ID": "tampered"}
        ).status_code
        == 401
    )
    assert hook(h, trigger, b'{"go":1,"go":2}').status_code == 422
    assert hook(h, trigger, b'{"api_key":"sensitive"}').status_code == 422
    assert hook(h, trigger, b"[" + b" " * (61 * 1024) + b"]").status_code == 413
    with Session(h.engine) as db:
        tenant_context(db, h.org)
        assert db.scalar(select(func.count()).select_from(TriggerEvent)) == 0


def test_trigger_limits_disabled_and_manual_negative_permissions(pg_identity):
    h = pg_identity
    workflow, trigger = setup(h, "manual", rate_limit_per_minute=1)
    endpoint = f"{root(h)}/{trigger['id']}"
    key = uuid4()
    first = h.client.post(endpoint + "/fire", json={}, headers=headers(h, key))
    assert first.status_code == 202, first.text
    assert (
        h.client.post(endpoint + "/fire", json={}, headers=headers(h, key)).json() == first.json()
    )
    assert h.client.post(endpoint + "/fire", json={}, headers=headers(h)).status_code == 429
    assert (
        h.client.put(endpoint + "/enabled", json={"enabled": False}, headers=h.headers).status_code
        == 200
    )
    assert h.client.post(endpoint + "/fire", json={}, headers=headers(h)).status_code == 409
    h.role("viewer")
    assert h.client.get(workflow + "/triggers").status_code == 200
    assert h.client.post(endpoint + "/fire", json={}, headers=headers(h)).status_code == 403
    assert (
        h.client.put(endpoint + "/enabled", json={"enabled": True}, headers=h.headers).status_code
        == 403
    )
    h.authenticate(h.other)
    assert (
        h.client.put(endpoint + "/enabled", json={"enabled": True}, headers=h.headers).status_code
        == 404
    )


def mark_due(h, trigger, at):
    with Session(h.engine) as db, db.begin():
        tenant_context(db, h.org)
        db.get(Trigger, UUID(trigger["id"])).next_fire_at = at or database_now(db).replace(
            second=0, microsecond=0
        )


def test_competing_schedulers_and_overlapping_schedule_are_atomic(pg_identity, monkeypatch):
    h = pg_identity
    _, trigger = setup(h, "cron", cron_expression="* * * * *", time_zone="UTC")
    anchor = datetime.now(UTC).replace(second=30, microsecond=0)
    monkeypatch.setattr("app.modules.triggers.scheduler.database_now", lambda _: anchor)
    mark_due(h, trigger, anchor.replace(second=0))
    with ThreadPoolExecutor(2) as pool:
        fired = list(pool.map(lambda _: fire_one(h.engine, h.settings, h.org), range(2)))
    assert sorted(fired) == [False, True]
    # A distinct due slot competes with the still active first run.
    with Session(h.engine) as db, db.begin():
        tenant_context(db, h.org)
        original = db.scalars(select(TriggerEvent)).one().scheduled_for
        row = db.get(Trigger, UUID(trigger["id"]))
        row.misfire_policy = "CATCH_UP"
        row.next_fire_at = original - timedelta(minutes=1)
    assert fire_one(h.engine, h.settings, h.org)
    with Session(h.engine) as db:
        tenant_context(db, h.org)
        assert set(db.scalars(select(TriggerEvent.outcome))) == {"ACCEPTED", "CAPACITY"}
        assert db.scalar(select(func.count()).select_from(WorkflowRun)) == 1
        assert db.scalar(select(func.count()).select_from(OutboxEvent)) == 1


@pytest.mark.parametrize(
    ("policy", "expected"), [("SKIP", ["MISFIRE"]), ("CATCH_UP", ["ACCEPTED", "ACCEPTED"])]
)
def test_schedule_misfire_and_bounded_catch_up(pg_identity, policy, expected):
    h = pg_identity
    _, trigger = setup(
        h,
        "cron",
        cron_expression="* * * * *",
        time_zone="America/New_York",
        misfire_policy=policy,
        max_catch_up=2,
        max_active_runs=8,
    )
    mark_due(h, trigger, datetime.now(UTC).replace(second=0, microsecond=0) - timedelta(minutes=15))
    assert fire_one(h.engine, h.settings, h.org)
    if policy == "CATCH_UP":
        assert fire_one(h.engine, h.settings, h.org)
    assert not fire_one(h.engine, h.settings, h.org)
    with Session(h.engine) as db:
        tenant_context(db, h.org)
        assert list(db.scalars(select(TriggerEvent.outcome))) == expected


def test_webhook_failure_rolls_back_receipt_run_and_outbox(pg_identity, monkeypatch):
    from app.modules.triggers import service

    h = pg_identity
    _, trigger = setup(h, "webhook")
    original = service.record

    def fail(*args, **kwargs):
        original(*args, **kwargs)
        raise RuntimeError("injected crash")

    with monkeypatch.context() as patch:
        patch.setattr(service, "record", fail)
        assert hook(h, trigger).status_code == 500
    with Session(h.engine) as db:
        tenant_context(db, h.org)
        for table in (TriggerEvent, WorkflowRun, OutboxEvent):
            assert db.scalar(select(func.count()).select_from(table)) == 0
    assert hook(h, trigger).status_code == 202


def test_scheduler_suspends_trigger_when_configurer_inactive(pg_identity, monkeypatch):
    h = pg_identity
    _, trigger = setup(h, "cron", cron_expression="* * * * *", time_zone="UTC")
    anchor = datetime.now(UTC).replace(second=30, microsecond=0)
    monkeypatch.setattr("app.modules.triggers.scheduler.database_now", lambda _: anchor)
    mark_due(h, trigger, anchor.replace(second=0))
    with Session(h.engine) as db, db.begin():
        db.get(User, h.owner).active = False
    assert fire_one(h.engine, h.settings, h.org)
    with Session(h.engine) as db:
        tenant_context(db, h.org)
        row = db.get(Trigger, UUID(trigger["id"]))
        assert row.enabled is False and row.next_fire_at is None
        assert db.scalars(select(TriggerEvent.outcome)).one() == "UNAUTHORIZED"
        assert db.scalar(select(func.count()).select_from(WorkflowRun)) == 0


def test_enabled_trigger_blocks_downgrade_until_disabled(pg_identity, migration_database):
    h = pg_identity
    _, env, root_path = migration_database
    _, trigger = setup(h, "cron", cron_expression="0 * * * *", time_zone="UTC")

    def migrate(*args):
        return subprocess.run(
            ["alembic", "-c", "apps/api/alembic.ini", *args],
            cwd=root_path,
            env=env,
            capture_output=True,
            text=True,
            timeout=30,
        )

    blocked = migrate("downgrade", "0006_worker_recovery")
    assert blocked.returncode != 0 and "disable managed triggers" in blocked.stderr
    response = h.client.put(
        f"{root(h)}/{trigger['id']}/enabled", json={"enabled": False}, headers=h.headers
    )
    assert response.status_code == 200
    down = migrate("downgrade", "0006_worker_recovery")
    assert down.returncode == 0, down.stderr
    up = migrate("upgrade", "head")
    assert up.returncode == 0, up.stderr
    check = migrate("check")
    assert check.returncode == 0, check.stdout + check.stderr
