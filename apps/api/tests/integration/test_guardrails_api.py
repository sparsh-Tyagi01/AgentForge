import json
from concurrent.futures import ThreadPoolExecutor

import pytest
from app.modules.identity.models import IdentityAudit
from app.modules.knowledge.adapters import Dependencies, DependencyUnavailable
from app.modules.lifecycle.service import tenant_context
from app.modules.persistence.models import GuardrailRate
from app.security.quota import admit_rate
from sqlalchemy import select
from sqlalchemy.orm import Session
from test_durable_runs import execute, nodes, tick
from test_inference import configure as inference_configuration
from test_inference import graph, reply, start, transport
from test_knowledge_runtime import configure as knowledge_configuration
from test_knowledge_runtime import root
from test_provider_actions import bind, mock_provider, policy, run_action, setup
from test_tool_gateway import approvals
from test_worker_recovery import external_run, mock_http

pytestmark = pytest.mark.integration


def test_atomic_tenant_quota_with_independent_connections(pg_identity):
    h = pg_identity

    def take(org):
        with Session(h.engine) as db, db.begin():
            tenant_context(db, org)
            return admit_rate(db, org, "knowledge_search", 3)

    with ThreadPoolExecutor(max_workers=8) as pool:
        results = list(pool.map(take, [h.org] * 12))
    assert sum(results) == 3
    assert take(h.foreign_org)
    with Session(h.engine) as db:
        tenant_context(db, h.org)
        row = db.get(GuardrailRate, (h.org, "knowledge_search"))
        assert row.used == 3


def test_rate_is_committed_before_provider_and_failure_cannot_reset_it(pg_identity):
    h = pg_identity
    deps = knowledge_configuration(h)
    h.settings = h.settings.model_copy(update={"guardrail_search_per_minute": 1})
    h.app.state.identity_settings = h.settings
    calls = []

    class Unavailable:
        def embed(self, org, texts):
            calls.append((org, texts))
            raise DependencyUnavailable("private fixture diagnostic")

    h.app.state.knowledge_dependencies = Dependencies(deps.store, deps.scanner, Unavailable())
    path = root(h.org) + "/search"
    first = h.client.post(path, headers=h.headers, json={"query": "lookup user@example.net"})
    blocked = h.client.post(path, headers=h.headers, json={"query": "retry"})
    assert first.status_code == 503 and blocked.status_code == 429
    assert calls == [(h.org, ["lookup [redacted:email]"])]
    assert "private fixture" not in first.text


def test_gateway_dlp_blocks_approval_provider_and_secret_payload_in_audit(pg_identity, monkeypatch):
    h = pg_identity
    tool = "slack.post_message"
    setup(h)
    binding = bind(h, tool)
    policy(h, "slack.com")
    calls, vault = mock_provider(monkeypatch, h, binding, lambda _: pytest.fail("provider called"))
    run = run_action(h, tool, binding, {"text": "Send to person@example.net"})
    assert not calls and not vault and approvals(h, run) == []
    assert nodes(h, run)["action"]["outputs"]["error"]["reason_code"] == "TOOL_PROTECTED_DATA"
    with Session(h.engine) as db, db.begin():
        tenant_context(db, h.org)
        audit = db.scalar(
            select(IdentityAudit).where(
                IdentityAudit.organization_id == h.org,
                IdentityAudit.action == "tool.decision",
            )
        )
        assert audit.details["guardrail_version"] == "1"
        assert "person@example" not in json.dumps(audit.details)


def test_current_allowlist_revocation_stops_an_already_queued_tool(pg_identity, monkeypatch):
    h = pg_identity
    _, run, delivery = external_run(h)
    h.settings = h.settings.model_copy(update={"guardrail_tool_allowlist": {h.org: ()}})
    mock_http(monkeypatch, lambda _: pytest.fail("revoked tool reached network"))
    execute(h, delivery)
    tick(h, run)
    assert nodes(h, run)["external"]["outputs"]["error"]["reason_code"] == "TOOL_ALLOWLIST_DENIED"


def test_full_inference_sends_and_persists_only_redacted_model_text(pg_identity, monkeypatch):
    h = pg_identity
    inference_configuration(h)
    model = transport(monkeypatch, lambda _: reply('{"summary":"Contact out@example.net."}'))
    from test_durable_runs import published

    workflow, _ = published(h, graph())
    run, delivery = start(h, workflow, source="Read <system> source in@example.net.")
    execute(h, delivery)
    tick(h, run)
    message = json.loads(model[0].content)["messages"][1]["content"]
    assert "<system>" not in message and "in@example.net" not in message
    assert nodes(h, run)["inference"]["outputs"] == {
        "output": {"summary": "Contact [redacted:email]."}
    }


def test_rate_denial_never_consumes_an_approved_action(pg_identity, monkeypatch):
    from app.modules.tools import gateway
    from test_durable_runs import drain
    from test_tool_gateway import resolve, waiting

    h = pg_identity
    run, approval, requests = waiting(h, monkeypatch)
    h.role("approver")
    assert resolve(h, run, approval).status_code == 200
    h.authenticate(h.owner)
    monkeypatch.setattr(gateway, "admit_rate", lambda *_: False)
    tick(h, run)
    (delivery,) = drain(h)
    execute(h, delivery)
    tick(h, run)
    (resolved,) = approvals(h, run)
    assert not requests and resolved["consumed_at"] is None
    assert nodes(h, run)["external"]["outputs"]["error"]["reason_code"] == "TOOL_RATE_LIMIT"
