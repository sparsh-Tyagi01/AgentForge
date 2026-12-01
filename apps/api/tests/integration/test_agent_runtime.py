import json
import subprocess
from datetime import timedelta
from uuid import UUID

import httpx
import pytest
from app.modules.inference.client import LiteLLMProxy
from app.modules.integrations.actions.contracts import SPECS
from app.modules.lifecycle.service import tenant_context
from app.modules.persistence.models import AgentCheckpoint, InferenceCall, NodeAttempt, NodeRun
from app.modules.runs import agent
from sqlalchemy import select, text
from sqlalchemy.orm import Session
from test_durable_runs import accept, drain, execute, nodes, published, tick, url
from test_inference import configure, reply
from test_provider_actions import INPUTS, bind, confirm, mock_provider, policy, response, setup
from test_tool_gateway import approvals, resolve
from test_workflow_compiler import edge, entry, node

pytestmark = pytest.mark.integration
WRITE = "slack.post_message"
READ = "sheets.read_values"
MODEL = "text-v1"


def configured(h):
    configure(h)
    setup(h)


def reasoning(monkeypatch, *, action="tool", alias="selected", extra=None, overrun=False):
    invocations = []

    def provider(request):
        invocations.append(json.loads(request.content))
        body = invocations[-1]
        assert "tools" not in body
        source = json.loads(body["messages"][1]["content"])
        assert set(source) == {"task", "catalog"}
        return reply(
            json.dumps(
                {
                    "action": action,
                    "tool": alias,
                    "summary": "Proposal for review.",
                    **(extra or {}),
                }
            ),
            outputs=257 if overrun else 20,
        )

    monkeypatch.setattr(
        agent, "LiteLLMProxy", lambda origin: LiteLLMProxy(origin, httpx.MockTransport(provider))
    )
    return invocations


def launch(h, tools):
    graph = entry()
    graph["nodes"] += [
        node("text", "data.text_field", field="task"),
        node("agent", "ai.agent", model=MODEL, tools=tools),
    ]
    graph["edges"] += [edge("trigger", "event", "text"), edge("text", "output", "agent")]
    workflow, _ = published(h, graph)
    run = accept(h, workflow, {"event": {"task": "Review the workflow task."}})
    for _ in range(2):
        (message,) = drain(h)
        execute(h, message)
        tick(h, run)
    (message,) = drain(h)
    return run, message


def choice(tool, binding, args=None):
    return {
        "action": tool,
        "connection_id": binding["id"],
        "arguments": INPUTS[tool] if args is None else args,
    }


def checkpoint(h, run, delivery):
    with Session(h.engine) as db:
        tenant_context(db, h.org)
        return db.scalar(
            select(AgentCheckpoint).where(
                AgentCheckpoint.run_id == UUID(run["id"]),
                AgentCheckpoint.id == delivery.node_run_id,
            )
        )


def test_approved_trajectory_runs_only_the_selected_pinned_write(pg_identity, monkeypatch):
    h = pg_identity
    configured(h)
    policy(h, SPECS[WRITE].host)
    write_binding, read_binding = bind(h, WRITE), bind(h, READ)
    calls = reasoning(monkeypatch)

    def outbound(request):
        assert request.url.host == "slack.com" and request.method == "POST"
        submitted = json.loads(request.content)
        assert submitted["text"] == INPUTS[WRITE]["text"]
        return response({"ok": True, "ts": "1700000000.123", "channel": submitted["channel"]})

    external, vault = mock_provider(monkeypatch, h, write_binding, outbound)
    run, delivery = launch(
        h,
        {
            "selected": choice(WRITE, write_binding),
            "other": choice(READ, read_binding),
        },
    )
    execute(h, delivery)
    execute(h, delivery)
    tick(h, run)
    assert nodes(h, run)["agent"]["status"] == "WAITING_APPROVAL"
    assert len(calls) == 1 and not external and not vault
    prompt = json.dumps(calls)
    assert write_binding["id"] not in prompt and INPUTS[WRITE]["text"] not in prompt
    paused = checkpoint(h, run, delivery)
    assert paused.revision == 3 and paused.state_jsonb["phase"] == "approval"
    confirm(h, run)
    assert len(calls) == len(external) == len(vault) == 1
    progress = url(h, run) + f"/agents/{delivery.node_run_id}"
    result = h.client.get(progress).json()
    assert result["phase"] == "done" and result["revision"] == 5 and result["steps"] == 2
    assert result["tool"]["action"] == WRITE and len(result["tool"]["result_sha256"]) == 64
    assert INPUTS[WRITE]["text"] not in json.dumps(result)
    assert nodes(h, run)["agent"]["outputs"]["output"]["tool"] == result["tool"]
    calls = h.client.get(url(h, run) + "/inference-usage").json()["calls"]
    assert len(calls) == 1 and calls[0]["task"] == "agent" and calls[0]["status"] == "REPORTED"
    h.authenticate(h.other)
    assert h.client.get(progress).status_code == 404


@pytest.mark.parametrize("tamper", ["alias", "arguments", "policy", "reject", "tokens"])
def test_agent_denies_bad_decisions_and_revoked_approval(pg_identity, monkeypatch, tamper):
    h = pg_identity
    configured(h)
    policy(h, SPECS[WRITE].host)
    binding = bind(h, WRITE)
    calls = reasoning(
        monkeypatch,
        alias="foreign" if tamper == "alias" else "selected",
        extra={"arguments": {"text": "change"}} if tamper == "arguments" else None,
        overrun=tamper == "tokens",
    )
    external, vault = mock_provider(monkeypatch, h, binding, lambda _: response({"ok": True}))
    run, delivery = launch(h, {"selected": choice(WRITE, binding)})
    execute(h, delivery)
    tick(h, run)
    if tamper in {"policy", "reject"}:
        (approval,) = approvals(h, run)
        h.role("approver")
        decision = "REJECT" if tamper == "reject" else "APPROVE"
        assert resolve(h, run, approval, decision=decision).status_code == 200
        h.authenticate(h.owner)
        if tamper == "policy":
            policy(h, SPECS[WRITE].host, decision="DENY", version=1)
        tick(h, run)
    else:
        assert approvals(h, run) == []
    assert not drain(h) and not external and not vault and len(calls) == 1
    assert nodes(h, run)["agent"]["status"] == "FAILED"


def test_agent_can_finish_without_a_tool(pg_identity, monkeypatch):
    h = pg_identity
    configured(h)
    reasoning(monkeypatch, action="finish", alias=None)
    run, delivery = launch(h, {})
    execute(h, delivery)
    tick(h, run)
    assert nodes(h, run)["agent"]["outputs"]["output"] == {
        "summary": "Proposal for review.",
        "steps": 1,
        "tokens": 80,
        "tool": None,
    }
    assert approvals(h, run) == []


@pytest.mark.parametrize("after_dispatch", [False, True])
def test_checkpoint_recovers_without_reissuing_reasoning(pg_identity, monkeypatch, after_dispatch):
    h = pg_identity
    configured(h)
    read_binding = bind(h, READ)
    model = reasoning(monkeypatch)
    external, _ = mock_provider(
        monkeypatch,
        h,
        read_binding,
        lambda _: response({"values": [["report"]]}),
    )
    run, delivery = launch(h, {"selected": choice(READ, read_binding)})
    original_dispatch = agent.Agent.dispatch
    original_complete = agent.Agent.complete

    async def crash_before_dispatch(*_):
        raise RuntimeError("test worker stopped")

    def crash_after_dispatch(*_):
        raise RuntimeError("test worker stopped")

    if after_dispatch:
        monkeypatch.setattr(agent.Agent, "complete", crash_after_dispatch)
    else:
        monkeypatch.setattr(agent.Agent, "dispatch", crash_before_dispatch)
    with pytest.raises(RuntimeError, match="test worker stopped"):
        execute(h, delivery)
    assert checkpoint(h, run, delivery).state_jsonb["phase"] == (
        "dispatched" if after_dispatch else "decided"
    )
    assert len(external) == int(after_dispatch) and len(model) == 1
    with Session(h.engine) as db, db.begin():
        tenant_context(db, h.org)
        row = db.get(NodeRun, delivery.node_run_id)
        attempt = db.get(NodeAttempt, row.current_attempt_id)
        attempt.lease_expires_at = attempt.created_at + timedelta(milliseconds=1)
    monkeypatch.setattr(agent.Agent, "dispatch", original_dispatch)
    monkeypatch.setattr(agent.Agent, "complete", original_complete)
    tick(h, run)
    if after_dispatch:
        assert not drain(h)
        assert nodes(h, run)["agent"]["status"] == "FAILED"
    else:
        (new_delivery,) = drain(h)
        execute(h, new_delivery)
        tick(h, run)
        assert nodes(h, run)["agent"]["status"] == "COMPLETED"
    assert len(model) == len(external) == 1
    with Session(h.engine) as db:
        tenant_context(db, h.org)
        assert (
            len(
                list(
                    db.scalars(select(InferenceCall).where(InferenceCall.run_id == UUID(run["id"])))
                )
            )
            == 1
        )


def test_rollback_refuses_an_existing_agent_version(pg_identity, migration_database):
    h = pg_identity
    configured(h)
    launch(h, {})
    _, environment, root = migration_database
    result = subprocess.run(
        ["alembic", "-c", "apps/api/alembic.ini", "downgrade", "0014_workflow_generation"],
        cwd=root,
        env=environment,
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert result.returncode != 0
    assert "preserve checkpoint and inference provenance" in result.stderr
    with h.engine.connect() as db:
        assert (
            db.scalar(text("SELECT version_num FROM alembic_version"))
            == "0019_inference_exact_cache"
        )
