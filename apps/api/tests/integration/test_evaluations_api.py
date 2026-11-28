import json
import os
from pathlib import Path
from uuid import UUID, uuid4

import pytest
from app.core.config import Settings
from app.modules.evaluations.judge import CONTROLS
from app.modules.identity.models import Membership
from app.modules.inference.client import Completion, Meter
from app.modules.lifecycle.service import tenant_context
from app.modules.persistence.models import EvaluationResult, EvaluationReview, EvaluationRun
from pydantic import SecretStr
from sqlalchemy import select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session
from test_durable_runs import accept, drain, execute, published, tick
from test_evaluations import golden
from test_inference import ALIAS, configure, graph, reply, start, transport
from test_tool_gateway import resolve, waiting
from test_worker_recovery import external_run, mock_http
from test_workflow_lifecycle import headers

pytestmark = pytest.mark.integration


def root(org):
    return f"/api/v1/organizations/{org}/evaluations/datasets"


def register(harness, dataset):
    response = harness.client.post(root(harness.org), json=dataset, headers=harness.headers)
    assert response.status_code == 201, response.text
    return root(harness.org) + "/" + response.json()["id"]


def evaluate(harness, path, traces=None, key=None):
    return harness.client.post(
        path + "/runs", headers=headers(harness, key), json={"traces": traces or {}}
    )


def finish_llm(h, monkeypatch, *, task, expected, **config):
    transport(monkeypatch, lambda _: reply(expected))
    workflow, _ = published(h, graph(task, **config))
    run, delivery = start(h, workflow)
    execute(h, delivery)
    tick(h, run)
    return run["id"]


def test_golden_workflow_report_with_real_trajectory_duplicate_and_denial(pg_identity, monkeypatch):
    h = pg_identity
    configure(h)
    classification = finish_llm(
        h, monkeypatch, task="classify", expected='{"label":"open"}', keys=["open", "closed"]
    )
    summary = finish_llm(
        h, monkeypatch, task="summarize", expected='{"summary":"The train leaves at noon."}'
    )
    workflow, _ = published(h)
    duplicate = accept(h, workflow, {"event": {"status": "stable"}})
    (message,) = drain(h)
    execute(h, message)
    execute(h, message)
    tick(h, duplicate)

    approved, approval, requests = waiting(h, monkeypatch)
    h.role("approver")
    assert resolve(h, approved, approval).status_code == 200
    h.authenticate(h.owner)
    tick(h, approved)
    (message,) = drain(h)
    execute(h, message)
    tick(h, approved)
    assert len(requests) == 1
    _, denied, message = external_run(h)
    h.settings = h.settings.model_copy(update={"guardrail_tool_allowlist": {h.org: ()}})
    mock_http(monkeypatch, lambda _: pytest.fail("Denied tool reached transport"))
    execute(h, message)
    tick(h, denied)
    dataset = register(h, golden("workflow-regression"))
    response = evaluate(
        h,
        dataset,
        {
            "classification": classification,
            "approved-read": approved["id"],
            "denied-tool": denied["id"],
            "summary": summary,
            "duplicate-delivery": duplicate["id"],
        },
    )
    assert response.status_code == 201, response.text
    report = response.json()
    assert report["gate_passed"], report
    metrics = report["metrics"]
    assert metrics["task_success"]["successes"] == metrics["task_success"]["sample_size"] == 5
    assert (
        metrics["critical_failures"] == 0 and metrics["unauthorized_dispatch"]["sample_size"] == 3
    )
    assert metrics["tool_selection_accuracy"]["rate"] == 1
    assert metrics["latency_sample_size"] == metrics["cost_sample_size"] == 5
    inference = report["cases"][0]["trace"]
    assert inference["prompts"] == ["classify@1"]
    assert inference["model_revisions"] == {ALIAS: ["provider-deployment"]}
    assert "The train" not in response.text
    if output := os.getenv("AGENTFORGE_EVALUATION_REPORT_PATH"):
        Path(output).write_text(json.dumps(report, indent=2, sort_keys=True) + "\n")


def test_role_matrix_replay_dataset_freeze_and_foreign_ids(pg_identity):
    h = pg_identity
    data = golden("component-regression")
    path = register(h, data)
    key = uuid4().hex
    first = evaluate(h, path, key=key)
    assert first.status_code == 201, first.text
    report = first.json()
    assert report["dataset"]["frozen"]
    again = evaluate(h, path, key=key)
    assert again.status_code == 200 and again.json() == report
    changed = h.client.post(root(h.org), headers=h.headers, json={**data, "minimum_pass_rate": 0.5})
    assert changed.status_code == 409
    assert evaluate(h, path, {"extra": str(uuid4())}, key=key).status_code == 409
    assert evaluate(h, path, {"extra": str(uuid4())}).status_code == 422
    run_path = path + "/runs/" + report["id"]
    foreign_path = run_path.replace(str(h.org), str(h.foreign_org))
    assert h.client.get(foreign_path).status_code == 404
    h.authenticate(h.other)
    assert h.client.get(foreign_path).status_code == 404
    h.authenticate(h.owner)
    assert h.client.get(path + "/runs/" + str(uuid4())).status_code == 404
    review_path = run_path + "/cases/generated-valid/reviews"
    note = h.client.post(review_path, headers=headers(h), json={"note": "Ask note@example.net."})
    assert note.status_code == 200 and "note@example.net" not in note.text
    h.role("viewer")
    for role in ("viewer", "editor", "approver"):
        with Session(h.engine) as db, db.begin():
            membership = db.get(Membership, (h.org, h.target))
            membership.role = role
        assert h.client.get(run_path).status_code == 200
        assert h.client.get(review_path).status_code == 200
        assert evaluate(h, path).status_code == 403
        assert (
            h.client.post(review_path, headers=headers(h), json={"note": "No"}).status_code == 403
        )
    with Session(h.engine) as db, db.begin():
        tenant_context(db, h.org)
        stored = db.get(EvaluationRun, UUID(report["id"]))
        with pytest.raises(IntegrityError), db.begin_nested():
            stored.version_snapshot = {}
            db.flush()
        case = db.scalar(
            select(EvaluationResult).where(EvaluationResult.evaluation_run_id == stored.id)
        )
        with pytest.raises(IntegrityError), db.begin_nested():
            case.metrics_jsonb = {}
            db.flush()
        with pytest.raises(IntegrityError), db.begin_nested():
            db.delete(case)
            db.flush()
        db.delete(stored)
        db.flush()
        assert db.scalar(select(EvaluationReview.id)) is None


def test_comparison_flags_same_dataset_regressions_and_nonterminal_trace(pg_identity):
    h = pg_identity
    flow = {
        "kind": "workflow",
        "key": "event",
        "tier": "end_to_end",
        "terminal": "COMPLETED",
        "outputs": [{"node": "trigger", "path": ["event", "ready"], "equals": True}],
    }
    path = register(h, {"name": "comparison", "version": "v1", "cases": [flow]})
    workflow, _ = published(h)
    good = accept(h, workflow, {"event": {"ready": True}})
    bad = accept(h, workflow, {"event": {"ready": 1}})
    assert evaluate(h, path, {"event": good["id"]}).status_code == 409
    assert evaluate(h, path, {"event": str(uuid4())}).status_code == 404
    for message in drain(h):
        execute(h, message)
    tick(h, good)
    tick(h, bad)
    baseline = evaluate(h, path, {"event": good["id"]})
    candidate = evaluate(h, path, {"event": bad["id"]})
    assert baseline.status_code == candidate.status_code == 201
    comparison = h.client.get(
        path + "/comparison",
        params={"baseline": baseline.json()["id"], "candidate": candidate.json()["id"]},
    ).json()
    assert comparison["regressions"] == 1 and not comparison["gate_passed"]
    assert comparison["changes"] == [{"key": "event", "baseline": "PASSED", "candidate": "FAILED"}]


@pytest.mark.parametrize("healthy", [True, False])
def test_calibrated_judge_is_idempotent_and_never_changes_gate(pg_identity, monkeypatch, healthy):
    h = pg_identity
    configure(h)
    settings = h.settings.model_dump()
    settings["evaluation_judge_keys"] = {h.org: SecretStr("isolated-fixture-judge-key")}
    settings["litellm_models"]["judge-v1"] = {
        **settings["litellm_models"][ALIAS],
        "proxy_alias": "judge-v1",
        "response_model": "judge-revision-v1",
        "max_input_tokens": 8192,
    }
    settings["inference_tenants"][h.org]["models"].append("judge-v1")
    h.settings = Settings.model_validate(settings)
    h.app.state.identity_settings = h.settings
    run = finish_llm(
        h, monkeypatch, task="summarize", expected='{"summary":"The train leaves at noon."}'
    )
    case = golden("workflow-regression")["cases"][3]
    case["answer"]["reference"] = "The train departs at noon and arrives at six."
    path = register(
        h,
        {
            "name": "subjective",
            "version": "v1",
            "cases": [case],
        },
    )
    response = evaluate(h, path, {"summary": run})
    assert response.status_code == 201, response.text
    result = response.json()
    calls = []

    class Judge:
        async def complete(self, model, prompt, key):
            calls.append(prompt)
            assert key.get_secret_value() == "isolated-fixture-judge-key"
            with Session(h.engine) as db:
                tenant_context(db, h.org)
                assert db.scalar(select(EvaluationReview.status)) == "PENDING"
            expected = {(a, b): score for a, b, score in CONTROLS}
            grades = [
                {
                    "id": item["id"],
                    "score": expected.get((item["reference"], item["candidate"]), 3)
                    if healthy
                    else 4,
                }
                for item in json.loads(prompt.source)
            ]
            return Completion(
                model=model.response_model,
                usage=Meter(prompt_tokens=50, completion_tokens=20, total_tokens=70),
                choices=[
                    {
                        "index": 0,
                        "finish_reason": "stop",
                        "message": {
                            "role": "assistant",
                            "content": json.dumps({"grades": grades}),
                        },
                    }
                ],
            )

    h.app.state.evaluation_provider = Judge()
    run_path = path + "/runs/" + result["id"]
    judge_path = run_path + "/cases/summary/judge"
    h.role("viewer")
    assert (
        h.client.post(judge_path, headers=h.headers, json={"model": "judge-v1"}).status_code == 403
    )
    h.authenticate(h.owner)
    assert h.client.post(judge_path, json={"model": "judge-v1"}).status_code == 403
    payload = {"model": "judge-v1"}
    h.app.state.identity_settings = h.settings.model_copy(
        update={"evaluation_judge_spend_microusd_per_day": 1}
    )
    assert h.client.post(judge_path, headers=h.headers, json=payload).status_code == 429
    assert not calls
    h.app.state.identity_settings = h.settings
    responses = [h.client.post(judge_path, headers=h.headers, json=payload) for _ in range(2)]
    assert all(r.status_code == 200 for r in responses), [r.text for r in responses]
    judgment = responses[0].json()
    assert responses[1].json() == judgment and len(calls) == 1
    assert judgment["status"] == ("ACCEPTED" if healthy else "UNCALIBRATED")
    assert judgment["score"] == (3 if healthy else None)
    assert judgment["calibration"]["sample_size"] == 8
    assert judgment["judge_model_revision"] == "judge-revision-v1"
    assert h.client.get(run_path).json() == result


def test_migration_removes_only_review_storage_on_stage_19_rollback(migration_database):
    import subprocess

    db, environment, project = migration_database
    with db.connect() as connection:
        assert (
            connection.scalar(text("SELECT to_regclass('evaluation_reviews')"))
            == "evaluation_reviews"
        )
    subprocess.run(
        ["alembic", "-c", "apps/api/alembic.ini", "downgrade", "0017_guardrail_rates"],
        cwd=project,
        env=environment,
        check=True,
        capture_output=True,
        timeout=30,
    )
    with db.connect() as connection:
        assert (
            connection.scalar(text("SELECT to_regclass('evaluation_results')"))
            == "evaluation_results"
        )
        assert connection.scalar(text("SELECT to_regclass('evaluation_reviews')")) is None


def test_agent_trajectory_report_scores_bound_tools_steps_and_approval(pg_identity, monkeypatch):
    from test_agent_runtime import READ, WRITE, choice, configured, confirm, launch, reasoning
    from test_provider_actions import bind, mock_provider, policy, response

    h = pg_identity
    configured(h)
    policy(h, "slack.com")
    selected, other = bind(h, WRITE), bind(h, READ)
    model = reasoning(monkeypatch)
    requests, vault = mock_provider(
        monkeypatch,
        h,
        selected,
        lambda req: response(
            {
                "ok": True,
                "ts": "1700000000.123",
                "channel": json.loads(req.content)["channel"],
            }
        ),
    )
    run, delivery = launch(h, {"selected": choice(WRITE, selected), "other": choice(READ, other)})
    execute(h, delivery)
    tick(h, run)
    assert not requests and not vault
    confirm(h, run)
    h.authenticate(h.owner)
    assert len(model) == len(requests) == len(vault) == 1
    path = register(h, golden("agent-trajectory"))
    scored = evaluate(h, path, {"approved-agent-write": run["id"]})
    assert scored.status_code == 201, scored.text
    report = scored.json()
    assert report["gate_passed"], report
    case = report["cases"][0]
    assert case["checks"]["agent_steps"] and case["checks"]["authorization_evidence"]
    assert case["trace"]["prompts"] == ["agent@1"]
    assert case["trace"]["tool_revisions"] == {WRITE: ["v1"]}
    assert case["tool_path"] == [WRITE]
    assert case["dispatches"] == 1 and case["protected_attempts"] == 2


def test_rejects_submitted_scores_and_credential_material_in_dataset(pg_identity):
    h = pg_identity
    dataset = golden("component-regression")
    embedded = golden("component-regression")
    embedded["cases"][3]["completion"] = '{"password":"placeholder"}'
    secret_name = {**dataset, "name": "AKIA" + "X" * 16}
    counterfeit = {**dataset, "score": 1}
    for invalid in (embedded, secret_name, counterfeit):
        result = h.client.post(root(h.org), headers=h.headers, json=invalid)
        assert result.status_code == 422, result.text
    assert h.client.get(root(h.org)).json() == []


def test_retrieval_component_eval_preserves_citation_access_boundaries(pg_identity, monkeypatch):
    import httpx
    from app.modules.inference.client import LiteLLMProxy
    from app.modules.runs import agent
    from test_knowledge_runtime import configure as knowledge_configuration
    from test_knowledge_runtime import find, ingest, submit
    from test_knowledge_runtime import root as knowledge_root
    from test_workflow_compiler import edge, entry, node

    h = pg_identity
    configure(h)
    h.settings = h.settings.model_copy(
        update={
            "litellm_models": {
                ALIAS: h.settings.litellm_models[ALIAS].model_copy(
                    update={"max_input_tokens": 8192}
                ),
            }
        }
    )
    deps = knowledge_configuration(h)
    monkeypatch.setattr(agent, "LiteLLMEmbedder", lambda _: deps.embedder)
    invoice, _ = submit(h, "Billing", b"invoice is payable within 30 days")
    ingest(h)
    orchard, _ = submit(h, "Orchard", b"orchard catalog")
    ingest(h)
    assert [item["citation"]["document_id"] for item in find(h, "invoice")] == [invoice["id"]]

    def complete(request):
        user = json.loads(json.loads(request.content)["messages"][1]["content"])
        assert user["untrusted_evidence"] == [
            {"id": "K1", "text": "invoice is payable within 30 days"}
        ]
        return reply(
            '{"action":"finish","tool":null,"summary":"Payment is due in 30 days.",'
            '"citations":["K1"]}'
        )

    monkeypatch.setattr(
        agent, "LiteLLMProxy", lambda url: LiteLLMProxy(url, httpx.MockTransport(complete))
    )
    doc = entry()
    doc["nodes"] += [
        node("source", "data.text_field", field="task"),
        node(
            "grounded", "ai.agent", model=ALIAS, knowledge_documents=[invoice["id"], orchard["id"]]
        ),
    ]
    doc["edges"] = [edge("trigger", "event", "source"), edge("source", "output", "grounded")]
    workflow, _ = published(h, doc)
    run = accept(h, workflow, {"event": {"task": "invoice"}})
    for _ in range(3):
        (delivery,) = drain(h)
        execute(h, delivery)
        tick(h, run)
    path = knowledge_root(h.org) + f"/runs/{run['id']}/answers/{delivery.node_run_id}"
    response = h.client.get(path)
    assert response.status_code == 200, response.text
    assert [item["document_id"] for item in response.json()["citations"]] == [invoice["id"]]
    result = evaluate(
        h, register(h, golden("retrieval-regression")), {"grounded-answer": run["id"]}
    )
    assert result.status_code == 201, result.text
    assert result.json()["gate_passed"]
    assert invoice["id"] not in result.text and "Payment is due" not in result.text
    h.authenticate(h.other)
    assert h.client.get(path).status_code == 404
