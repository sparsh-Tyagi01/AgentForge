import json
import os
from datetime import timedelta
from pathlib import Path
from time import sleep
from uuid import uuid4

import httpx
import pytest
from app.core.config import Settings
from app.modules.inference import executor
from app.modules.inference.client import LiteLLMProxy
from app.modules.lifecycle.service import tenant_context
from app.modules.persistence.models import InferenceCache
from app.security.identity import now
from sqlalchemy import select, text, update
from sqlalchemy.orm import Session
from test_durable_runs import execute, nodes, published, tick
from test_evaluations import golden
from test_evaluations_api import evaluate, register
from test_inference import ALIAS, configure, graph, reply, start, transport, usage

pytestmark = pytest.mark.integration
FAST = "text-fast"
INPUTS = {
    "opened": "The request is open.",
    "closed": "The request was closed.",
    "reopened": "The case was reopened.",
}


def profile(h, **options):
    h.settings = Settings.model_validate(
        {
            **h.settings.model_dump(),
            "inference_optimization": {h.org: options},
            "inference_cache_secret": "isolated-test-only-cache-key-" + "x" * 32,
        }
    )
    h.app.state.identity_settings = h.settings


def classify(h, workflow, value):
    run, message = start(h, workflow, source=value)
    execute(h, message)
    tick(h, run)
    return run


def spend(h, organization=None):
    return h.client.get(f"/api/v1/organizations/{organization or h.org}/inference/spend")


def test_cache_scope_exact_freshness_permissions_and_budget_receipts(pg_identity, monkeypatch):
    h = pg_identity
    configure(h)
    calls = transport(monkeypatch, lambda _: reply('{"label":"open"}'))
    workflow, version = published(h, graph("classify", keys=["open", "closed"]))
    options = {
        "exact_classification_ttl_seconds": 120,
        "exact_classification_workflow_versions": [version],
    }
    profile(h, **options)
    original = classify(h, workflow, "Queue is open")
    warm = classify(h, workflow, "Queue is open")
    assert len(calls) == 1 and nodes(h, warm)["inference"]["outputs"] == {
        "output": {"label": "open"},
    }
    assert usage(h, warm)["calls"] == []
    assert len(usage(h, original)["calls"]) == 1
    assert spend(h).json()["models"][0]["exact_cache_hits"] == 1
    assert spend(h, h.foreign_org).status_code == 404

    changed = classify(h, workflow, "Queue is open ")
    assert len(usage(h, changed)["calls"]) == 1 and len(calls) == 2
    profile(h, **options, cache_epoch=2)
    classify(h, workflow, "Queue is open")
    assert len(calls) == 3
    with Session(h.engine) as db, db.begin():
        tenant_context(db, h.org)
        db.execute(
            update(InferenceCache)
            .where(InferenceCache.organization_id == h.org)
            .values(
                created_at=now() - timedelta(seconds=130),
                expires_at=now() - timedelta(seconds=5),
            )
        )
    classify(h, workflow, "Queue is open")
    assert len(calls) == 4

    h.role("admin")
    classify(h, workflow, "Queue is open")
    assert len(calls) == 5  # An equally privileged actor cannot reuse the owner's entry.
    pending, delivery = start(h, workflow, source="Queue is open")
    with Session(h.engine) as db, db.begin():
        db.execute(
            text(
                "UPDATE memberships SET role='viewer' WHERE user_id=:user AND organization_id=:org"
            ),
            {"user": h.target, "org": h.org},
        )
    execute(h, delivery)
    tick(h, pending)
    assert len(calls) == 5
    assert spend(h).status_code == 403
    h.authenticate(h.owner)
    assert nodes(h, pending)["inference"]["outputs"]["error"]["code"] == "UNAUTHORIZED"


def test_cache_forced_rls_isolates_identical_key_across_tenants(pg_identity):
    h = pg_identity
    role = "af_cache_" + uuid4().hex
    schema = h.engine.url.query["options"].split("=", 1)[1]
    with h.engine.begin() as connection:
        connection.execute(text(f"CREATE ROLE {role} NOLOGIN NOBYPASSRLS"))
        connection.execute(text(f"GRANT USAGE ON SCHEMA {schema} TO {role}"))
        connection.execute(text(f"GRANT SELECT, INSERT ON inference_exact_cache TO {role}"))
    try:
        with Session(h.engine) as db, db.begin():
            db.execute(text(f"SET LOCAL ROLE {role}"))
            for org, label in [(h.org, "open"), (h.foreign_org, "closed")]:
                tenant_context(db, org)
                db.add(
                    InferenceCache(
                        organization_id=org,
                        key="a" * 64,
                        label=label,
                        created_at=now(),
                        expires_at=now() + timedelta(minutes=1),
                    )
                )
                db.flush()
                assert list(db.scalars(select(InferenceCache.label))) == [label]
    finally:
        with h.engine.begin() as connection:
            connection.execute(text(f"DROP OWNED BY {role}"))
            connection.execute(text(f"DROP ROLE {role}"))


def test_ab_gate_routes_same_corpus_with_measured_cost_and_latency(pg_identity, monkeypatch):
    h = pg_identity
    configure(h)
    settings = h.settings.model_dump()
    original = settings["litellm_models"][ALIAS]
    original["routing_boundary"] = "test-region"
    settings["litellm_models"][FAST] = {
        **original,
        "proxy_alias": FAST,
        "response_model": "test-fast-revision",
        "input_microusd_per_million": original["input_microusd_per_million"] // 2,
        "output_microusd_per_million": original["output_microusd_per_million"] // 2,
    }
    settings["inference_tenants"][h.org]["models"].append(FAST)
    h.settings = Settings.model_validate(settings)
    h.app.state.identity_settings = h.settings

    calls = []

    def fixture(request):
        calls.append(request)
        job = json.loads(request.content)
        source = job["messages"][1]["content"]
        fallback = job["model"] != FAST
        if fallback:
            # Keep the controlled provider difference above normal local/CI scheduling jitter.
            sleep(2.5)
        content = '{"label":"closed"}' if source == INPUTS["closed"] else '{"label":"open"}'
        return reply(content, model="provider-deployment" if fallback else "test-fast-revision")

    monkeypatch.setattr(
        executor, "LiteLLMProxy", lambda origin: LiteLLMProxy(origin, httpx.MockTransport(fixture))
    )
    baseline, _ = published(h, graph("classify", keys=["open", "closed"]))
    alternate = graph("classify", keys=["open", "closed"])
    alternate["nodes"][-1]["config"]["model"] = FAST
    candidate, _ = published(h, alternate)
    data = register(h, golden("inference-routing"))
    cohorts = [{}, {}]
    for key, value in INPUTS.items():
        for workflow, cohort in zip((baseline, candidate), cohorts, strict=True):
            cohort[key] = classify(h, workflow, value)["id"]
    reports = []
    for cohort in cohorts:
        result = evaluate(h, data, cohort)
        assert result.status_code == 201, result.text
        reports.append(result.json())
    a, b = reports
    comparison = h.client.get(
        data + "/comparison",
        params={
            "baseline": a["id"],
            "candidate": b["id"],
        },
    ).json()
    assert comparison["gate_passed"] and comparison["regressions"] == 0
    assert [row["metrics"]["task_success"]["sample_size"] for row in reports] == [3, 3]
    assert b["metrics"]["cost_picos_per_success"] * 2 == a["metrics"]["cost_picos_per_success"]
    assert b["metrics"]["p95_latency_ms"] < a["metrics"]["p95_latency_ms"]
    policy = {
        "task": "classify",
        "requested": ALIAS,
        "candidate": FAST,
        "baseline_report": a["id"],
        "candidate_report": b["id"],
        "minimum_samples": 3,
    }
    profile(h, routes=[policy])
    routed = classify(h, baseline, INPUTS["opened"])
    assert json.loads(calls[-1].content)["model"] == FAST
    assert usage(h, routed)["calls"][0]["model"] == FAST
    changed, _ = published(h, graph("classify", keys=["open", "closed", "waiting"]))
    classify(h, changed, INPUTS["opened"])
    assert json.loads(calls[-1].content)["model"] == "configured-model"
    profile(h, routes=[{**policy, "minimum_samples": 4}])
    pinned = classify(h, baseline, INPUTS["opened"])
    assert usage(h, pinned)["calls"][0]["model"] == ALIAS
    if output := os.environ.get("AGENTFORGE_OPTIMIZATION_REPORT_PATH"):
        Path(output).write_text(
            json.dumps(
                {
                    "provider_mode": "fixtures with controlled baseline delay",
                    "comparison": comparison,
                    "selected_alias": FAST,
                    "pinned_fallback_alias": ALIAS,
                },
                indent=2,
                sort_keys=True,
            )
            + "\n"
        )


def test_concurrency_admission_refuses_before_provider(pg_identity, monkeypatch):
    from app.modules.runs.worker import claim

    h = pg_identity
    configure(h)
    profile(h, max_inflight=1)
    calls = transport(monkeypatch, lambda _: pytest.fail("in-flight limit bypassed"))
    workflow, _ = published(h, graph("classify", keys=["open", "closed"]))
    _, first = start(h, workflow, source="One")
    with Session(h.engine) as db, db.begin():
        assert claim(db, first, settings=h.settings).permit is not None
    run, second = start(h, workflow, source="Two")
    with Session(h.engine) as db, db.begin():
        blocked = claim(db, second, settings=h.settings)
        assert blocked.rejection.reason_code == "LLM_CONCURRENCY_LIMIT"
        assert blocked.permit is None
    assert len(calls) == 0 and usage(h, run)["calls"] == []


def test_provider_budget_stops_new_calls_and_preserves_zero_cost_cache_hits(
    pg_identity, monkeypatch
):
    h = pg_identity
    configure(h, requests_per_day=1)
    calls = transport(monkeypatch, lambda _: reply('{"label":"open"}'))
    workflow, version = published(h, graph("classify", keys=["open", "closed"]))
    profile(
        h, exact_classification_ttl_seconds=120, exact_classification_workflow_versions=[version]
    )
    classify(h, workflow, "Same input")
    warm = classify(h, workflow, "Same input")
    blocked = classify(h, workflow, "Changed input")
    assert len(calls) == 1
    assert nodes(h, warm)["inference"]["outputs"] == {"output": {"label": "open"}}
    assert (
        nodes(h, blocked)["inference"]["outputs"]["error"]["reason_code"] == "LLM_BUDGET_EXHAUSTED"
    )
    report = spend(h).json()
    assert report["accounted_requests"] == report["request_limit"] == 1
    assert report["models"][0]["exact_cache_hits"] == 1
