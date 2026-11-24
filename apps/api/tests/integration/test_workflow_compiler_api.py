from datetime import timedelta
from uuid import uuid4

import pytest
from app.modules.persistence.models import Connection
from app.security.identity import now
from sqlalchemy.orm import Session
from test_workflow_compiler import entry, node

pytestmark = pytest.mark.integration


def url(org):
    return f"/api/v1/organizations/{org}/workflow-compiler"


def test_permissions_and_structured_errors(pg_identity):
    h = pg_identity
    endpoint = url(h.org) + "/validate"
    assert h.client.post(endpoint, json=entry(), headers=h.headers).status_code == 200
    assert h.client.post(endpoint, json=entry()).status_code == 403
    assert (
        h.client.post(url(h.foreign_org) + "/validate", json=entry(), headers=h.headers).status_code
        == 404
    )
    assert h.client.get(url(h.foreign_org) + "/nodes").status_code == 404
    secret = "bad_field_never_echo"
    invalid = h.client.post(endpoint, json=dict(entry(), **{secret: "private"}), headers=h.headers)
    assert invalid.status_code == 422
    assert invalid.json()["errors"][0]["code"] == "invalid_document"
    assert secret not in invalid.text and "private" not in invalid.text
    for raw in (b'{"name":', b'{"name": 1, "name": 2}', b'{"value":NaN}'):
        result = h.client.post(
            endpoint, content=raw, headers={**h.headers, "Content-Type": "application/json"}
        )
        assert result.status_code in {400, 422}
        assert result.json()["errors"][0]["code"] == "invalid_document"

    def chunks():
        for _ in range(5):
            yield b" " * 65536

    large = h.client.post(
        endpoint, content=chunks(), headers={**h.headers, "Content-Type": "application/json"}
    )
    assert large.status_code == 413
    assert large.json()["errors"][0]["code"] == "document_too_large"
    h.role("viewer")
    assert h.client.get(url(h.org) + "/nodes").status_code == 403
    assert h.client.post(endpoint, json=entry(), headers=h.headers).status_code == 403
    h.client.cookies.clear()
    assert h.client.get(url(h.org) + "/nodes").status_code == 401
    assert h.client.post(endpoint, json=entry(), headers=h.headers).status_code == 401


def test_real_connection_scope_checks_and_catalog_permissions(pg_identity):
    h = pg_identity
    endpoint = url(h.org) + "/validate"
    with Session(h.engine) as db, db.begin():
        ids = {}
        for label, org, status, scopes, expiry in [
            ("own", h.org, "ACTIVE", ["pull_requests:read"], None),
            ("foreign", h.foreign_org, "ACTIVE", ["pull_requests:read"], None),
            ("revoked", h.org, "REVOKED", ["pull_requests:read"], None),
            ("scope", h.org, "ACTIVE", [], None),
            ("expired", h.org, "ACTIVE", ["pull_requests:read"], now() - timedelta(seconds=1)),
        ]:
            id_ = uuid4()
            ids[label] = str(id_)
            db.add(
                Connection(
                    id=id_,
                    organization_id=org,
                    provider="github",
                    status=status,
                    granted_scopes=scopes,
                    credential_ref="secret://fixture/connection",
                    provider_metadata={},
                    expires_at=expiry,
                )
            )

    def check(connection_id):
        graph = entry()
        graph["nodes"][0] = node("trigger", "github.pr_trigger", connection_id=connection_id)
        return h.client.post(endpoint, json=graph, headers=h.headers)

    assert check(ids["own"]).status_code == 200
    unknown = check(str(uuid4())).json()
    for label in ("foreign", "revoked", "scope", "expired"):
        result = check(ids[label])
        assert result.status_code == 422 and result.json() == unknown
    assert unknown["errors"][0]["code"] == "unauthorized_node"
    h.role("editor")
    assert check(ids["own"]).json() == unknown
    catalog = h.client.get(url(h.org) + "/nodes").json()
    assert "manual.trigger" in {item["type"] for item in catalog}
    assert "github.pr_trigger" not in {item["type"] for item in catalog}
    assert h.client.post(endpoint, json=entry(), headers=h.headers).status_code == 200


def test_http_compiler_policy_is_tenant_scoped_and_role_checked(pg_identity):
    from test_workflow_compiler import edge

    h = pg_identity
    h.app.state.identity_settings = h.settings.model_copy(
        update={
            "http_egress_hosts": {
                h.org: ("reports.example.net",),
                h.foreign_org: ("foreign.example.net",),
            },
        }
    )
    document = entry()
    document["nodes"].append(node("read", "http.request", url="https://reports.example.net/health"))
    document["edges"].append(edge("trigger", "event", "read"))

    endpoint = url(h.org) + "/validate"
    allowed = h.client.post(endpoint, json=document, headers=h.headers)
    assert allowed.status_code == 200, allowed.text
    plan = allowed.json()["plan"]
    assert plan["capabilities"] == ["http.request.read"]
    assert plan["limits"]["conservative_work_seconds"] == 27
    entries = h.client.get(url(h.org) + "/nodes").json()
    manifest = next(item for item in entries if item["type"] == "http.request")
    assert manifest["max_attempts"] == 2 and manifest["side_effect"] == "read"
    document["nodes"][1]["config"]["url"] = "https://foreign.example.net/health"
    denied = h.client.post(endpoint, json=document, headers=h.headers)
    assert denied.status_code == 422
    assert denied.json()["errors"][0]["code"] == "unauthorized_node"
    assert "foreign.example.net" not in denied.text
    document["nodes"][1]["config"]["url"] = "https://reports.example.net/health"
    h.role("editor")
    assert h.client.post(endpoint, json=document, headers=h.headers).json() == denied.json()
