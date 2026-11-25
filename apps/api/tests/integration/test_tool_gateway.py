import json
import subprocess
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from uuid import UUID, uuid4

import httpx
import pytest
from app.modules.identity.models import IdentityAudit, Membership
from app.modules.lifecycle.service import tenant_context
from app.modules.persistence.models import (
    Approval,
    NodeAttempt,
    NodeRun,
    WorkflowRun,
    WorkflowVersion,
)
from app.modules.runs import orchestrator, worker
from app.modules.tools.gateway import authorize_tool, canonical_hash
from sqlalchemy import select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session
from test_durable_runs import accept, drain, execute, nodes, published, tick, url
from test_worker_recovery import external_run, json_response, mock_http
from test_workflow_compiler import edge, entry, node

pytestmark = pytest.mark.integration
TOOL = "http.request.read"
TARGET = "https://reports.example.net/read"


def publish(h, decision="REQUIRE_APPROVAL", *, current=0, **options):
    path = f"/api/v1/organizations/{h.org}/tool-policy"
    return h.client.post(
        path,
        headers=h.headers,
        json={
            "current_version": current,
            "policy": {"default": "DENY", "hosts": {"reports.example.net": decision}, **options},
        },
    )


def approvals(h, run):
    response = h.client.get(url(h, run) + "/approvals")
    assert response.status_code == 200, response.text
    return response.json()


def resolve(h, run, approval, *, decision="APPROVE", digest=None, headers=None, base=None):
    return h.client.post(
        (base or url(h, run)) + f"/approvals/{approval['id']}/decision",
        headers=h.headers if headers is None else headers,
        json={"decision": decision, "action_hash": digest or approval["action_hash"]},
    )


def waiting(h, monkeypatch, *, ttl=900):
    assert publish(h, approval_ttl_seconds=ttl).status_code == 201
    requests = []

    def outbound(request):
        requests.append(request)
        return json_response()

    mock_http(monkeypatch, outbound)
    _, run, message = external_run(h)
    execute(h, message)
    execute(h, message)
    tick(h, run)
    assert nodes(h, run)["external"]["status"] == "WAITING_APPROVAL"
    (approval,) = approvals(h, run)
    assert approval["status"] == "REQUESTED" and approval["url"] == TARGET
    assert not requests and not drain(h)
    return run, approval, requests


def test_approval_wait_authorize_once_and_audit(pg_identity, monkeypatch):
    h = pg_identity
    run, approval, requests = waiting(h, monkeypatch)
    assert resolve(h, run, approval).status_code == 403  # separation of duties
    h.role("approver")
    assert resolve(h, run, approval, headers={}).status_code == 403
    assert resolve(h, run, approval, digest="0" * 64).status_code == 409
    assert resolve(h, run, approval, digest="wrong").status_code == 422
    assert resolve(h, run, approval).json()["status"] == "APPROVED"
    assert resolve(h, run, approval).json()["status"] == "APPROVED"
    assert not requests
    tick(h, run)
    (resumed,) = drain(h)
    with ThreadPoolExecutor(max_workers=2) as pool:
        list(pool.map(lambda _: execute(h, resumed), range(2)))
    tick(h, run)
    assert len(requests) == 1
    assert requests[0].method == "GET" and not requests[0].headers.get("authorization")
    (closed,) = approvals(h, run)
    assert closed["status"] == "CONSUMED" and closed["consumed_at"]
    assert resolve(h, run, approval).status_code == 409
    h.authenticate(h.owner)
    assert nodes(h, run)["external"]["outputs"] == {"output": {"ok": True}}
    with Session(h.engine) as db:
        tenant_context(db, h.org)
        decisions = list(
            db.scalars(
                select(IdentityAudit).where(
                    IdentityAudit.action == "tool.decision",
                    IdentityAudit.organization_id == h.org,
                )
            )
        )
        assert {item.details["decision"] for item in decisions} == {"ALLOW", "REQUIRE_APPROVAL"}
        assert all(item.details["action_hash"] == closed["action_hash"] for item in decisions)
        assert TARGET not in json.dumps([item.details for item in decisions])


@pytest.mark.parametrize("invalidate", ["policy", "role", "initiator", "egress"])
def test_resume_rechecks_current_grants_and_policy(pg_identity, monkeypatch, invalidate):
    h = pg_identity
    run, approval, requests = waiting(h, monkeypatch)
    h.role("approver")
    assert resolve(h, run, approval).status_code == 200
    h.authenticate(h.owner)
    # Queue the resume first to exercise revalidation in the worker itself.
    tick(h, run)
    (resume,) = drain(h)
    if invalidate == "policy":
        assert publish(h, "ALLOW", current=1).status_code == 201
    elif invalidate == "egress":
        h.settings = h.settings.model_copy(update={"http_egress_hosts": {}})
    else:
        with Session(h.engine) as db, db.begin():
            user_id = h.target if invalidate == "role" else h.owner
            if invalidate == "initiator":
                # Preserve the organization owner invariant while making the requester ineligible.
                db.execute(
                    update(Membership)
                    .where(Membership.organization_id == h.org, Membership.user_id == h.target)
                    .values(role="owner")
                )
            db.execute(
                update(Membership)
                .where(Membership.organization_id == h.org, Membership.user_id == user_id)
                .values(role="viewer")
            )
    execute(h, resume)
    tick(h, run)
    assert not requests
    if invalidate == "initiator":
        h.authenticate(h.target)
    assert nodes(h, run)["external"]["status"] == "FAILED"
    assert approvals(h, run)[0]["status"] == "REVOKED"


@pytest.mark.parametrize("ending", ["REJECT", "REVOKE", "EXPIRE", "CANCEL"])
def test_reject_revoke_expire_and_cancel_without_calling_provider(pg_identity, monkeypatch, ending):
    h = pg_identity
    run, approval, requests = waiting(h, monkeypatch, ttl=30)
    if ending in {"REJECT", "REVOKE"}:
        h.role("approver")
        assert resolve(h, run, approval, decision=ending).status_code == 200
        h.authenticate(h.owner)
    elif ending == "CANCEL":
        assert h.client.post(url(h, run) + "/cancel", headers=h.headers).status_code == 202
    tick(h, run, future=timedelta(seconds=31 if ending == "EXPIRE" else 0))
    assert not requests and not drain(h)
    expected = {
        "REJECT": "REJECTED",
        "REVOKE": "REVOKED",
        "EXPIRE": "EXPIRED",
        "CANCEL": "REVOKED",
    }[ending]
    assert approvals(h, run)[0]["status"] == expected
    assert h.client.get(url(h, run)).json()["status"] == (
        "CANCELLED" if ending == "CANCEL" else "FAILED"
    )


def test_policy_role_matrix_schema_and_revision(pg_identity):
    h = pg_identity
    path = f"/api/v1/organizations/{h.org}/tool-policy"
    assert h.client.get(path).json()["version"] == 0
    assert publish(h, hosts={"*.example.net": "ALLOW"}).status_code == 422
    assert publish(h, max_calls_per_run=True).status_code == 422
    assert publish(h, max_calls_per_run=0).status_code == 422
    assert (
        h.client.post(path, json={"current_version": 0, "policy": {}}, headers={}).status_code
        == 403
    )
    assert publish(h, "DENY").status_code == 201
    assert publish(h, "ALLOW").status_code == 409
    h.role("viewer")
    assert h.client.get(path).status_code == 403
    assert publish(h, "ALLOW", current=1).status_code == 403
    h.authenticate(h.other)
    assert h.client.get(path).status_code == 404


def test_policy_deny_and_foreign_approval_access(pg_identity, monkeypatch):
    h = pg_identity
    run, approval, requests = waiting(h, monkeypatch)
    h.authenticate(h.other)
    foreign = f"/api/v1/organizations/{h.foreign_org}/runs/{run['id']}"
    assert h.client.get(foreign + "/approvals").status_code == 404
    assert resolve(h, run, approval, base=foreign).status_code == 404
    assert resolve(h, run, approval).status_code == 404
    h.authenticate(h.owner)
    assert publish(h, "DENY", current=1).status_code == 201
    tick(h, run)
    assert approvals(h, run)[0]["status"] == "REVOKED"
    assert nodes(h, run)["external"]["outputs"]["error"]["reason_code"] == "APPROVAL_POLICY_CHANGED"
    _, denied, message = external_run(h)
    execute(h, message)
    tick(h, denied)
    assert nodes(h, denied)["external"]["outputs"]["error"]["reason_code"] == "TOOL_POLICY_DENIED"
    assert not requests


def test_malicious_proposals_are_rejected_inside_gateway(pg_identity):
    h = pg_identity
    _, run, message = external_run(h)
    with Session(h.engine) as db, db.begin():
        claimed = worker.claim(db, message)  # establish attempt without arming outbound
        assert claimed.rejection == "UNAUTHORIZED"
        run_row = db.get(WorkflowRun, UUID(run["id"]))
        node_row = db.get(NodeRun, message.node_run_id)
        attempt = db.get(NodeAttempt, claimed.context.attempt_id)
        version = db.get(WorkflowVersion, run_row.workflow_version_id)
        at = orchestrator.database_now(db)
        valid = {
            "run_id": run_row.id,
            "node_id": "external",
            "tool": TOOL,
            "arguments": {"url": TARGET},
            "idempotency_key": attempt.id.hex,
        }
        for attack in (
            {"tool": "gmail.send_email"},
            {"connection_id": str(uuid4())},
            {"arguments": {"url": "https://localhost/", "headers": {"Authorization": "bad"}}},
            {"arguments": {"url": "https://reports.example.net/other"}},
            {"arguments": {"url": TARGET + "?leak=secret"}},
            {"run_id": uuid4()},
            {"node_id": "trigger"},
            {"idempotency_key": uuid4().hex},
            {"tenant_id": str(h.foreign_org)},
        ):
            denial = authorize_tool(
                db, h.settings, run_row, node_row, attempt, version, {**valid, **attack}, at
            )
            assert denial.code == "UNAUTHORIZED"
            assert attempt.external_started_at is None
        permit = authorize_tool(db, h.settings, run_row, node_row, attempt, version, valid, at)
        assert permit.url == TARGET
        duplicate = authorize_tool(db, h.settings, run_row, node_row, attempt, version, valid, at)
        assert duplicate.code == "UNAUTHORIZED"


def test_approval_binding_and_downgrade_guard(pg_identity, monkeypatch, migration_database):
    h = pg_identity
    run, approval, _ = waiting(h, monkeypatch)
    with Session(h.engine) as db, db.begin():
        tenant_context(db, h.org)
        row = db.get(Approval, UUID(approval["id"]))
        node = db.get(NodeRun, row.node_run_id)
        assert row.action_hash == canonical_hash(
            db,
            node,
            row.policy_version_id,
            row.arguments_jsonb,
            dict(reversed(list(row.target_jsonb.items()))),
        )
        assert row.action_hash != canonical_hash(
            db,
            node,
            row.policy_version_id,
            {"url": TARGET + "2"},
            row.target_jsonb,
        )
        for change in (
            {"arguments_jsonb": {"url": TARGET + "2"}},
            {"target_jsonb": {"host": "other.example.com"}},
            {"action_hash": "0" * 64},
            {"initiator_id": h.other},
            {"status": "APPROVED", "approver_id": h.owner},
        ):
            with pytest.raises(IntegrityError), db.begin_nested():
                db.execute(update(Approval).where(Approval.id == row.id).values(**change))
    _, env, root = migration_database
    result = subprocess.run(
        ["alembic", "-c", "apps/api/alembic.ini", "downgrade", "0009_integration_oauth"],
        cwd=root,
        env=env,
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert result.returncode != 0
    assert "gateway policy or pending approvals prevent downgrade" in result.stderr
    assert approvals(h, run)[0]["status"] == "REQUESTED"


def test_approved_provider_error_does_not_reuse_grant(pg_identity, monkeypatch):
    h = pg_identity
    run, approval, _ = waiting(h, monkeypatch)
    h.role("approver")
    assert resolve(h, run, approval).status_code == 200
    h.authenticate(h.owner)
    requests = []

    def unavailable(request):
        requests.append(request)
        return httpx.Response(503)

    mock_http(monkeypatch, unavailable)
    tick(h, run)
    (message,) = drain(h)
    execute(h, message)
    tick(h, run)
    assert len(requests) == 1 and not drain(h)
    assert nodes(h, run)["external"]["outputs"]["error"]["code"] == "HTTP_UNAVAILABLE"
    assert approvals(h, run)[0]["status"] == "CONSUMED"


def test_per_run_quota_is_reserved_before_each_call(pg_identity, monkeypatch):
    h = pg_identity
    h.settings = h.settings.model_copy(
        update={"http_egress_hosts": {h.org: ("reports.example.net",)}}
    )
    h.app.state.identity_settings = h.settings
    assert publish(h, "ALLOW", max_calls_per_run=1).status_code == 201
    graph = entry()
    for node_id in ("left", "right"):
        graph["nodes"].append(node(node_id, "http.request", url=TARGET))
        graph["edges"].append(edge("trigger", "event", node_id))
    workflow, _ = published(h, graph)
    run = accept(h, workflow)
    requests = []

    def outbound(request):
        requests.append(request)
        return json_response()

    mock_http(monkeypatch, outbound)
    (trigger,) = drain(h)
    execute(h, trigger)
    tick(h, run)
    with ThreadPoolExecutor(max_workers=2) as pool:
        list(pool.map(lambda message: execute(h, message), drain(h)))
    tick(h, run)
    assert len(requests) == 1
    results = nodes(h, run)
    (denied,) = [results[item] for item in ("left", "right") if results[item]["status"] == "FAILED"]
    assert denied["outputs"]["error"]["reason_code"] == "TOOL_QUOTA_EXCEEDED"
