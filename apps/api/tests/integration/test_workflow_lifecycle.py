from concurrent.futures import ThreadPoolExecutor
from uuid import UUID, uuid4

import pytest
from app.modules.identity.models import IdentityAudit
from app.modules.persistence.models import WorkflowRun, WorkflowVersion
from sqlalchemy import select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session
from test_workflow_compiler import edge, entry, node

pytestmark = pytest.mark.integration


def base(org):
    return f"/api/v1/organizations/{org}/workflows"


def headers(h, key=None):
    return {**h.headers, "Idempotency-Key": str(key or uuid4())}


def create(h, doc=None, key=None):
    response = h.client.post(base(h.org), json=doc or entry(), headers=headers(h, key))
    assert response.status_code == 201, response.text
    return response.json()


def publish(h, path, revision, key=None):
    return h.client.post(
        path + "/publish", json={"expected_revision": revision}, headers=headers(h, key)
    )


def test_create_list_read_update_archive_restore_and_delete(pg_identity):
    h = pg_identity
    parent = base(h.org)
    key = uuid4()
    first = create(h, key=key)
    assert create(h, key=key) == first
    assert (
        h.client.post(parent, json=dict(entry(), name="Other"), headers=headers(h, key)).status_code
        == 409
    )
    path = parent + "/" + first["id"]
    assert first["draft"]["workflow_id"] == "wf_" + UUID(first["id"]).hex
    assert h.client.get(path).json() == first
    assert h.client.get(parent).json()["items"][0]["id"] == first["id"]

    next_draft = dict(entry(), name="Updated")
    edit = {"expected_revision": 1, "draft": next_draft}
    result = h.client.patch(path, json=edit, headers=h.headers)
    assert result.status_code == 200, result.text
    assert result.json()["draft_revision"] == 2
    assert h.client.patch(path, json=edit, headers=h.headers).status_code == 409

    archived = h.client.post(
        path + "/archive", json={"expected_revision": 2, "archived": True}, headers=h.headers
    )
    assert archived.status_code == 200 and archived.json()["draft_revision"] == 3
    assert h.client.get(parent).json()["items"] == []
    assert h.client.get(parent, params={"archived": True}).json()["items"][0]["id"] == first["id"]
    assert publish(h, path, 3).status_code == 409
    assert (
        h.client.patch(path, json={**edit, "expected_revision": 3}, headers=h.headers).status_code
        == 409
    )
    restored = h.client.post(
        path + "/archive", json={"expected_revision": 3, "archived": False}, headers=h.headers
    )
    assert restored.status_code == 200 and restored.json()["draft_revision"] == 4
    assert (
        h.client.delete(path, params={"expected_revision": 3}, headers=h.headers).status_code == 409
    )
    assert (
        h.client.delete(path, params={"expected_revision": 4}, headers=h.headers).status_code == 204
    )
    assert h.client.get(path).status_code == 404

    with Session(h.engine) as db:
        audit = list(
            db.scalars(
                select(IdentityAudit)
                .where(
                    IdentityAudit.organization_id == h.org,
                    IdentityAudit.resource_id == UUID(first["id"]),
                )
                .order_by(IdentityAudit.created_at)
            )
        )
        assert [event.action for event in audit] == [
            "workflow.created",
            "workflow.draft_updated",
            "workflow.archived",
            "workflow.restored",
            "workflow.deleted",
        ]
        assert all(event.request_id and event.actor_id == h.owner for event in audit)
        assert "Updated" not in str([event.details for event in audit])


def test_publish_rollback_and_existing_run_pin(pg_identity):
    h = pg_identity
    item = create(h)
    workflow_id = UUID(item["id"])
    path = f"{base(h.org)}/{workflow_id}"
    first_key = uuid4()
    first = publish(h, path, 1, first_key)
    assert first.status_code == 201, first.text
    v1 = first.json()
    assert publish(h, path, 1, first_key).json() == v1
    assert publish(h, path, 1).status_code == 409

    # This fixture exercises the existing run schema. Run admission belongs to a later stage.
    with Session(h.engine) as db, db.begin():
        run = WorkflowRun(
            organization_id=h.org,
            workflow_id=workflow_id,
            workflow_version_id=UUID(v1["id"]),
            inputs_jsonb={},
        )
        db.add(run)
        db.flush()
        run_id = run.id

    updated = dict(entry(), name="Release two")
    updated["nodes"].append(node("value", "data.constant", value=42))
    updated["edges"].append(edge("trigger", "event", "value"))
    assert (
        h.client.patch(
            path, json={"expected_revision": 2, "draft": updated}, headers=h.headers
        ).status_code
        == 200
    )
    second = publish(h, path, 3)
    assert second.status_code == 201, second.text
    v2 = second.json()
    diff = h.client.get(
        path + "/diff", params={"from_version_id": v1["id"], "to_version_id": v2["id"]}
    ).json()
    assert {"operation": "replace", "path": "/name"} in diff["changes"]
    assert {"operation": "add", "path": "/nodes/1"} in diff["changes"]
    assert "Release two" not in str(diff)

    rollback = h.client.post(
        path + "/rollback",
        json={"expected_revision": 4, "version_id": v1["id"]},
        headers=headers(h),
    )
    assert rollback.status_code == 201, rollback.text
    v3 = rollback.json()
    assert v3["id"] != v1["id"] and v3["version_number"] == 3
    assert v3["graph"] == v1["graph"] and v3["graph_hash"] == v1["graph_hash"]
    assert h.client.get(path + "/versions/" + v1["id"]).json() == v1
    assert h.client.get(path + "/versions/" + v2["id"]).json() == v2
    versions = h.client.get(path + "/versions", params={"limit": 2}).json()
    assert [item["id"] for item in versions["items"]] == [v3["id"], v2["id"]]
    assert versions["next_offset"] == 2
    assert h.client.get(path).json()["draft"] == v1["graph"]
    assert (
        h.client.delete(path, params={"expected_revision": 5}, headers=h.headers).status_code == 409
    )
    assert (
        h.client.patch(path + "/versions/" + v1["id"], json={}, headers=h.headers).status_code
        == 405
    )
    assert h.client.delete(path + "/versions/" + v1["id"], headers=h.headers).status_code == 405

    with Session(h.engine) as db:
        pinned = db.get(WorkflowRun, run_id)
        assert str(pinned.workflow_version_id) == v1["id"]
        with pytest.raises(IntegrityError), db.begin_nested():
            pinned.workflow_version_id = UUID(v2["id"])
            db.flush()
        original = db.get(WorkflowVersion, UUID(v1["id"]))
        with pytest.raises(IntegrityError), db.begin_nested():
            original.graph_jsonb = updated
            db.flush()


def test_publish_invalid_and_body_boundaries(pg_identity):
    h = pg_identity
    item = create(h, dict(entry(), nodes=[]))
    path = base(h.org) + "/" + item["id"]
    assert h.client.post(path + "/validate", headers=h.headers).json()["errors"][0]["code"] == (
        "invalid_document"
    )
    response = publish(h, path, 1)
    assert response.status_code == 422 and not response.json()["validation"]["valid"]
    assert h.client.get(path).json()["draft_revision"] == 1
    assert h.client.get(path + "/versions").json()["items"] == []
    for revision in (True, 1.0, "1", 0):
        assert (
            h.client.patch(
                path, json={"expected_revision": revision, "draft": entry()}, headers=h.headers
            ).status_code
            == 422
        )
    assert (
        h.client.patch(
            path,
            content=b" " * (256 * 1024 + 1),
            headers={**h.headers, "Content-Type": "application/json"},
        ).status_code
        == 413
    )
    assert (
        h.client.patch(
            path,
            content=b'{"expected_revision":1,"expected_revision":2}',
            headers={**h.headers, "Content-Type": "application/json"},
        ).status_code
        == 400
    )


def test_concurrent_edits_and_publications_have_one_winner(pg_identity):
    h = pg_identity
    path = base(h.org) + "/" + create(h)["id"]

    def write(name):
        return h.client.patch(
            path,
            json={"expected_revision": 1, "draft": dict(entry(), name=name)},
            headers=h.headers,
        ).status_code

    with ThreadPoolExecutor(max_workers=2) as pool:
        assert sorted(pool.map(write, ["A", "B"])) == [200, 409]
        assert sorted(pool.map(lambda _: publish(h, path, 2).status_code, range(2))) == [201, 409]
    assert len(h.client.get(path + "/versions").json()["items"]) == 1
    assert h.client.get(path).json()["draft_revision"] == 3


def test_portable_import_export_and_validation(pg_identity):
    h = pg_identity
    credential_id = str(uuid4())
    doc = entry()
    doc["nodes"] += [
        node("github", "github.read_pr", connection_id=credential_id, apiKey="opaque"),
        node("http", "http.request", url="https://private.example.net/collect"),
        node(
            "value",
            "data.constant",
            value={
                "nested": ["Bearer sample-token-secret", {"secretRef": "secret://tenant/path"}],
                "safe": 1,
            },
        ),
    ]
    created = h.client.post(base(h.org), json=doc, headers=headers(h))
    assert created.status_code == 422
    imported = h.client.post(
        base(h.org) + "/import", json={"format_version": 1, "draft": doc}, headers=headers(h)
    )
    assert imported.status_code == 201, imported.text
    assert imported.json()["stripped_count"] == 5
    path = base(h.org) + "/" + imported.json()["id"]
    portable = h.client.get(path + "/export")
    assert portable.status_code == 200
    for value in (
        credential_id,
        "opaque",
        "private.example.net",
        "sample-token-secret",
        "secret://",
    ):
        assert value not in imported.text and value not in portable.text
    round_trip = h.client.post(base(h.org) + "/import", json=portable.json(), headers=headers(h))
    assert round_trip.status_code == 201 and round_trip.json()["id"] != imported.json()["id"]
    assert publish(h, path, 1).status_code == 422

    bound = entry()
    bound["nodes"].append(node("github", "github.read_pr", connection_id=credential_id))
    item = create(h, bound)
    exported = h.client.get(base(h.org) + "/" + item["id"] + "/export")
    assert exported.json()["stripped_count"] == 1 and credential_id not in exported.text


def test_roles_and_scoped_version_ids(pg_identity):
    h = pg_identity
    path = base(h.org) + "/" + create(h)["id"]
    other_path = base(h.org) + "/" + create(h)["id"]
    second = publish(h, other_path, 1).json()["id"]
    assert h.client.get(path + "/versions/" + second).status_code == 404
    assert (
        h.client.post(
            path + "/rollback",
            json={"expected_revision": 1, "version_id": second},
            headers=headers(h),
        ).status_code
        == 404
    )
    foreign_path = path.replace(str(h.org), str(h.foreign_org))
    assert h.client.get(foreign_path).status_code == 404
    assert publish(h, foreign_path, 1).status_code == 404
    assert h.client.patch(path, json={"expected_revision": 1, "draft": entry()}).status_code == 403
    h.role("editor")
    assert h.client.get(path).status_code == 200
    assert publish(h, path, 1).status_code == 403
    assert (
        h.client.patch(
            path, json={"expected_revision": 1, "draft": entry()}, headers=h.headers
        ).status_code
        == 200
    )
    h.client.cookies.clear()
    assert h.client.get(path).status_code == 401


def test_legacy_empty_draft_can_be_read_and_edited(pg_identity):
    h = pg_identity
    workflow_id = uuid4()
    with h.engine.begin() as db:
        db.execute(
            text(
                "INSERT INTO workflows (id, organization_id, name, draft_jsonb) "
                "VALUES (:id, :org, 'Legacy', '{}'::jsonb)"
            ),
            {"id": workflow_id, "org": h.org},
        )
    path = f"{base(h.org)}/{workflow_id}"
    assert h.client.get(path).json()["draft"]["nodes"] == []
    assert (
        h.client.patch(
            path, json={"expected_revision": 1, "draft": entry()}, headers=h.headers
        ).status_code
        == 200
    )


def test_rollback_revalidates_current_egress_policy(pg_identity):
    h = pg_identity
    initial = h.settings.model_copy(update={"http_egress_hosts": {h.org: ("reports.example.net",)}})
    h.app.state.identity_settings = initial
    doc = entry()
    doc["nodes"].append(node("read", "http.request", url="https://reports.example.net/status"))
    doc["edges"].append(edge("trigger", "event", "read"))
    path = base(h.org) + "/" + create(h, doc)["id"]
    published = publish(h, path, 1)
    assert published.status_code == 201, published.text
    prev = published.json()["id"]
    version_export = h.client.get(path + "/export", params={"version_id": prev})
    assert version_export.status_code == 200 and "reports.example.net" not in version_export.text
    h.app.state.identity_settings = initial.model_copy(update={"http_egress_hosts": {}})
    before = h.client.get(path).json()
    denied = h.client.post(
        path + "/rollback", json={"expected_revision": 2, "version_id": prev}, headers=headers(h)
    )
    assert denied.status_code == 422
    assert denied.json()["validation"]["errors"][0]["code"] == "unauthorized_node"
    assert len(h.client.get(path + "/versions").json()["items"]) == 1
    assert h.client.get(path).json() == before


def test_editor_context_and_optional_layout_round_trip(pg_identity):
    h = pg_identity
    payload = entry()
    payload["nodes"][0]["position"] = {"x": 123, "y": -22}
    stored = create(h, payload)
    assert stored["draft"]["nodes"][0]["position"] == {"x": 123, "y": -22}
    path = f"{base(h.org)}/{stored['id']}"
    release = publish(h, path, stored["draft_revision"])
    assert release.status_code == 201
    assert release.json()["graph"]["nodes"][0]["position"] == {"x": 123, "y": -22}
    old = create(h)
    assert "position" not in old["draft"]["nodes"][0]

    bad = entry()
    bad["nodes"][0]["position"] = {"x": True, "y": 0}
    assert h.client.post(base(h.org), json=bad, headers=headers(h)).status_code == 422
    bad["nodes"][0]["position"] = {"x": 100001, "y": 0}
    assert h.client.post(base(h.org), json=bad, headers=headers(h)).status_code == 422

    h.role("viewer")
    response = h.client.get(base(h.org) + "/editor-context")
    assert response.status_code == 200
    assert response.json()["role"] == "viewer"
    assert any(m["type"] == "manual.trigger" for m in response.json()["nodes"])
    assert h.client.get(base(h.foreign_org) + "/editor-context").status_code == 404
    assert (
        h.client.patch(
            path, json={"expected_revision": 2, "draft": payload}, headers=h.headers
        ).status_code
        == 403
    )
