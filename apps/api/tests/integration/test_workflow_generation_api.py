import json
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from threading import Event
from uuid import UUID, uuid4

import httpx
import pytest
from app.core.config import Settings
from app.modules.generation import routes
from app.modules.generation.engine import EXAMPLE
from app.modules.identity.models import Membership
from app.modules.inference.client import LiteLLMProxy
from app.modules.lifecycle.service import tenant_context
from app.modules.persistence.models import WorkflowGeneration, WorkflowRun, WorkflowVersion
from app.security.identity import now
from sqlalchemy import select
from sqlalchemy.orm import Session
from test_inference import reply
from test_workflow_generation import proposal

pytestmark = pytest.mark.integration
MODEL = "text-v1"
KEY = "generation-test-virtual-key"
GOAL = "Summarize the text from the manual event."


def configure(h, *, budget=12):
    settings = Settings.model_validate(
        {
            **h.settings.model_dump(),
            "litellm_origin": "https://models.example.net",
            "litellm_models": {
                MODEL: {
                    "proxy_alias": "configured-model",
                    "response_model": "provider-deployment",
                    "max_input_tokens": 8192,
                    "max_output_tokens": 512,
                    "input_microusd_per_million": 2_000_000,
                    "output_microusd_per_million": 6_000_000,
                }
            },
            "inference_tenants": {h.org: {"models": [MODEL]}},
            "generation_keys": {h.org: KEY},
            "generation_requests_per_day": budget,
        }
    )
    h.app.state.identity_settings = settings


def path(org):
    return f"/api/v1/organizations/{org}/workflow-generations"


def submit(h, *, goal=GOAL, model=MODEL, key=None, org=None, headers=None):
    return h.client.post(
        path(org or h.org),
        json={"prompt": goal, "model": model},
        headers=headers or {**h.headers, "Idempotency-Key": key or str(uuid4())},
    )


def mock_proxy(h, outputs):
    requests = []

    def provider(request):
        requests.append(json.loads(request.content))
        assert request.headers["authorization"] == f"Bearer {KEY}"
        assert request.url.path == "/v1/chat/completions"
        assert "tools" not in requests[-1] and requests[-1]["max_tokens"] == 512
        assert requests[-1]["disable_fallbacks"] is True
        payload = next(outputs)
        if isinstance(payload, httpx.Response):
            return payload
        if callable(payload):
            payload = payload()
        return reply(json.dumps(payload) if not isinstance(payload, str) else payload)

    h.app.state.generation_provider = LiteLLMProxy(
        "https://models.example.net", httpx.MockTransport(provider)
    )
    return requests


def test_repair_persists_editable_draft_and_provenance_without_runs(pg_identity):
    h = pg_identity
    configure(h)
    calls = mock_proxy(h, iter([proposal(config={"model": "foreign"}), proposal()]))
    assert h.client.get(path(h.org) + "/models").json() == [MODEL]
    key = str(uuid4())
    response = submit(h, key=key)
    assert response.status_code == 200, response.text
    out = response.json()
    assert out["status"] == "draft" and out["attempts"] == 2
    assert out["provenance"]["original_draft"]["name"] == out["workflow"]["name"]
    assert len(out["provenance"]["graph_sha256"]) == 64
    assert out["permissions"] == {
        "capabilities": ["llm.inference"],
        "external_effects": ["sends_workflow_input_to_configured_model"],
        "manual_publish_required": True,
    }
    assert (
        json.loads(calls[1]["messages"][1]["content"])["repair"][0]["code"] == "model_not_allowed"
    )
    assert submit(h, key=key).json() == out and len(calls) == 2
    assert submit(h, key=key, goal="A different prompt").status_code == 409
    saved = h.client.get(path(h.org) + "/" + out["id"])
    assert saved.json() == out
    workflow_path = f"/api/v1/organizations/{h.org}/workflows/{out['workflow']['id']}"
    with Session(h.engine) as db:
        tenant_context(db, h.org)
        generation = db.get(WorkflowGeneration, UUID(out["id"]))
        assert generation and generation.charged_picos == 480_000_000
        assert GOAL not in json.dumps(generation.result)
        assert db.scalar(select(WorkflowRun.id)) is None
        assert db.scalar(select(WorkflowVersion.id)) is None
        tenant_context(db, h.foreign_org)
        assert (
            db.scalar(
                select(WorkflowGeneration.id).where(
                    WorkflowGeneration.organization_id == h.foreign_org
                )
            )
            is None
        )
    changed = h.client.patch(
        workflow_path,
        headers=h.headers,
        json={
            "expected_revision": 1,
            "draft": dict(out["workflow"]["draft"], name="Edited generated draft"),
        },
    )
    assert changed.status_code == 200
    refreshed = h.client.get(path(h.org) + "/" + out["id"]).json()
    assert refreshed["provenance"] == out["provenance"]
    assert refreshed["workflow"]["name"] == "Edited generated draft"
    assert (
        h.client.post(
            workflow_path + "/archive",
            headers=h.headers,
            json={"expected_revision": 2, "archived": True},
        ).status_code
        == 200
    )
    assert (
        h.client.delete(
            workflow_path, headers=h.headers, params={"expected_revision": 3}
        ).status_code
        == 204
    )
    assert h.client.get(path(h.org) + "/" + out["id"]).json()["workflow"] is None


@pytest.mark.parametrize("role", ["editor", "viewer", "approver"])
def test_generation_role_matrix(pg_identity, role):
    h = pg_identity
    configure(h)
    calls = mock_proxy(h, iter([]))
    h.role(role)
    assert submit(h).status_code == 403
    assert h.client.get(path(h.org) + "/models").status_code == 403
    assert not calls


def test_missing_and_bounded_failure(pg_identity):
    h = pg_identity
    configure(h, budget=3)
    missing = dict(EXAMPLE, nodes=[], edges=[], missing=["destination", "external_connection"])
    calls = mock_proxy(h, iter([missing, "{bad", proposal("http.request"), httpx.Response(503)]))
    assert submit(h, org=h.foreign_org).status_code == 404
    assert submit(h, model="foreign").status_code == 403
    assert submit(h, headers={"Idempotency-Key": "no-csrf"}).status_code == 403
    assert submit(h, goal="A secret AQ." + "X" * 40).status_code == 422
    response = submit(h, goal="Send this workflow result to external@example.org.")
    assert response.json()["status"] == "needs_input"
    assert "external@example.org" not in json.dumps(calls)
    failed = submit(h).json()
    assert failed["status"] == "failed" and failed["attempts"] == 2
    assert failed["issues"][0]["code"] == "node_not_allowed"
    unavailable = submit(h).json()
    assert (
        unavailable["attempts"] == 1 and unavailable["issues"][0]["code"] == "provider_unavailable"
    )
    assert submit(h).status_code == 429
    assert len(calls) == 4
    with Session(h.engine) as db:
        tenant_context(db, h.org)
        assert (
            db.scalar(
                select(WorkflowGeneration.workflow_id).where(
                    WorkflowGeneration.workflow_id.is_not(None)
                )
            )
            is None
        )
        row = db.get(WorkflowGeneration, UUID(unavailable["id"]))
        assert row and row.charged_picos == row.reserved_picos


def test_duplicate_during_provider_call_cannot_dispatch_again(pg_identity):
    h = pg_identity
    configure(h)
    entered, proceed = Event(), Event()

    def pause():
        entered.set()
        assert proceed.wait(5)
        return EXAMPLE

    calls = mock_proxy(h, iter([pause]))
    key = str(uuid4())
    with ThreadPoolExecutor(max_workers=1) as pool:
        first = pool.submit(submit, h, key=key)
        try:
            assert entered.wait(5)
            pending = submit(h, key=key)
            assert pending.status_code == 202 and pending.json()["status"] == "pending"
            assert submit(h).status_code == 429
        finally:
            proceed.set()
        assert first.result(8).json()["status"] == "draft"
    assert len(calls) == 1


def test_provider_meter_overrun_quarantines_model(pg_identity):
    h = pg_identity
    configure(h)
    calls = mock_proxy(h, iter([reply(json.dumps(EXAMPLE), inputs=8193)]))
    response = submit(h)
    assert response.status_code == 200
    result = response.json()
    assert result["issues"][0]["code"] == "meter_overrun"
    assert result["attempts"] == 1
    assert submit(h).status_code == 503
    assert len(calls) == 1


def test_membership_is_revalidated_before_draft_persistence(pg_identity):
    h = pg_identity
    configure(h)

    def remove_membership():
        with Session(h.engine) as db:
            db.add(Membership(organization_id=h.org, user_id=h.other, role="owner"))
            db.flush()
            membership = db.get(Membership, (h.org, h.owner))
            assert membership
            db.delete(membership)
            db.commit()
        return EXAMPLE

    calls = mock_proxy(h, iter([remove_membership]))
    assert submit(h).status_code == 404
    assert len(calls) == 1
    with Session(h.engine) as db:
        tenant_context(db, h.org)
        generation = db.scalar(select(WorkflowGeneration))
        assert generation and generation.workflow_id is None
        assert generation.result is None


def test_late_provider_reply_cannot_create_a_draft(pg_identity, monkeypatch):
    h = pg_identity
    configure(h)
    clock = [now()]
    monkeypatch.setattr(routes, "now", lambda: clock[0])

    def cross_deadline():
        clock[0] += timedelta(seconds=61)
        return EXAMPLE

    calls = mock_proxy(h, iter([cross_deadline]))
    response = submit(h)
    assert response.status_code == 200
    result = response.json()
    assert result["status"] == "failed"
    assert result["issues"][0]["code"] == "interrupted"
    assert result["workflow"] is None and len(calls) == 1
