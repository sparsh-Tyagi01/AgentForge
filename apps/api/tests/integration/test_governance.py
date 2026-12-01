from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from uuid import UUID, uuid4

import pytest
from app.modules.governance import assets, team
from app.modules.identity.models import IdentityAudit, Membership, User
from app.modules.lifecycle.service import preview, tenant_context
from app.modules.persistence.models import TeamInvitation, WorkflowAPIKey, WorkflowAsset
from app.security.identity import SESSION_COOKIE, digest, now
from fastapi.testclient import TestClient
from sqlalchemy import select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session
from test_durable_runs import published
from test_lifecycle import enable
from test_tool_gateway import publish as publish_policy
from test_tool_gateway import resolve, waiting
from test_triggers import hook, setup
from test_workflow_compiler import edge, entry, node
from test_workflow_lifecycle import headers

pytestmark = pytest.mark.integration


def root(org):
    return f"/api/v1/organizations/{org}"


def set_quota(h, **limits):
    return h.client.put(
        root(h.org) + "/quotas",
        headers=h.headers,
        json={"expected_revision": 0, "limits": limits},
    )


def member(h, user, role, *, email=None):
    with Session(h.engine) as db, db.begin():
        if role is not None:
            db.add(Membership(organization_id=h.org, user_id=user, role=role))
        if email is not None:
            db.get(User, user).email = email


def issue(h, *, email="Teammate@example.test", role="editor"):
    return h.client.post(
        root(h.org) + "/invitations", headers=headers(h), json={"email": email, "role": role}
    )


def redeem(h, token, org=None):
    return h.client.post(
        root(org or h.org) + "/invitations/accept", headers=h.headers, json={"token": token}
    )


def test_invite_token_is_bound_to_verified_mailbox_and_consumed_once(pg_identity):
    h = pg_identity
    member(h, h.target, None, email="Teammate@EXAMPLE.test")
    response = issue(h)
    assert response.status_code == 201, response.text
    assert response.headers["Cache-Control"] == "no-store"
    token = response.json()["token"]
    with Session(h.engine) as db, db.begin():
        tenant_context(db, h.org)
        row = db.scalars(select(TeamInvitation)).one()
        assert row.token_hash == digest(token)
        assert row.email_hash != "Teammate@example.test"
    assert token not in h.client.get(root(h.org) + "/invitations").text
    h.authenticate(h.other)
    assert redeem(h, token).status_code == 404
    h.authenticate(h.target)
    assert redeem(h, token, h.foreign_org).status_code == 404
    missing_csrf = h.client.post(root(h.org) + "/invitations/accept", json={"token": token})
    assert missing_csrf.status_code == 403
    response = redeem(h, token)
    assert response.status_code == 200, response.text
    assert response.json() == {"user_id": str(h.target), "role": "editor"}
    assert redeem(h, token).status_code == 404
    assert issue(h).status_code == 403


def test_invitation_role_and_issuer_revocation(pg_identity):
    h = pg_identity
    member(h, h.target, "admin")
    member(h, h.other, None, email="Teammate@example.test")
    h.authenticate(h.target)
    assert issue(h, role="owner").status_code == 422
    assert issue(h, role="admin").status_code == 403
    invite = issue(h).json()
    h.authenticate(h.owner)
    assert (
        h.client.delete(root(h.org) + f"/members/{h.target}", headers=h.headers).status_code == 200
    )
    h.authenticate(h.other)
    assert redeem(h, invite["token"]).status_code == 404
    h.authenticate(h.owner)
    new_invite = issue(h).json()
    path = root(h.org) + "/invitations/" + new_invite["invitation"]["id"]
    assert h.client.delete(path, headers=h.headers).status_code == 200
    h.authenticate(h.other)
    assert redeem(h, new_invite["token"]).status_code == 404


def test_quota_admission_and_idempotency_are_serialized(pg_identity):
    h = pg_identity
    settings = {"max_workflows": 1, "max_members": 1, "max_api_keys": 0}
    response = set_quota(h, **settings)
    assert response.status_code == 200, response.text
    assert response.json()["revision"] == 1
    assert set_quota(h, **settings).status_code == 409
    assert (
        h.client.put(
            root(h.org) + "/quotas",
            headers=h.headers,
            json={"expected_revision": 1, "limits": {"max_daily_runs": True}},
        ).status_code
        == 422
    )
    assert issue(h).status_code == 429
    member_path = root(h.org) + f"/members/{h.target}"
    assert h.client.put(member_path, headers=h.headers, json={"role": "editor"}).status_code == 429
    assert (
        h.client.post(
            root(h.org) + "/service-accounts",
            headers=h.headers,
            json={"name": "Legacy", "scopes": ["organization:read"]},
        ).status_code
        == 429
    )

    def create(key):
        with TestClient(h.app, base_url="https://testserver", cookies=h.client.cookies) as client:
            return client.post(root(h.org) + "/workflows", headers=headers(h, key), json=entry())

    keys = [str(uuid4()), str(uuid4())]
    with ThreadPoolExecutor(2) as executor:
        results = list(executor.map(create, keys))
    assert sorted(item.status_code for item in results) == [201, 429]
    winner = next(index for index, item in enumerate(results) if item.status_code == 201)
    assert create(keys[winner]).json()["id"] == results[winner].json()["id"]
    h.authenticate(h.other)
    assert h.client.get(root(h.org) + "/quotas").status_code == 404
    assert h.client.get(root(h.foreign_org) + "/quotas").json()["configured"] is False


def test_run_quota_counts_admissions_and_preserves_receipt(pg_identity):
    h = pg_identity
    workflow, version = published(h)
    assert set_quota(h, max_daily_runs=1).status_code == 200
    key = str(uuid4())
    first = h.client.post(workflow + "/runs", headers=headers(h, key), json={"version_id": version})
    assert first.status_code == 202, first.text
    assert (
        h.client.post(
            workflow + "/runs", headers=headers(h, key), json={"version_id": version}
        ).json()["id"]
        == first.json()["id"]
    )
    assert (
        h.client.post(
            workflow + "/runs", headers=headers(h), json={"version_id": version}
        ).status_code
        == 429
    )
    assert h.client.get(root(h.org) + "/quotas").json()["daily_runs"] == 1


def source(h, graph=None):
    workflow, version = published(h, graph)
    return {"workflow_id": workflow.rsplit("/", 1)[1], "version_id": version}


def test_template_share_clone_and_revocation_enforce_distinct_roles(pg_identity):
    h = pg_identity
    member(h, h.target, "editor")
    origin = source(h)
    base = root(h.org)
    clone = h.client.post(
        base + "/workflows/clone", headers=headers(h), json={**origin, "name": "Independent draft"}
    )
    assert clone.status_code == 201, clone.text
    template = h.client.post(base + "/workflow-templates", headers=headers(h), json=origin)
    assert template.status_code == 201, template.text
    assert (
        h.client.post(
            base + "/workflow-shares",
            headers=headers(h),
            json={**origin, "recipient_id": str(h.other)},
        ).status_code
        == 404
    )
    share = h.client.post(
        base + "/workflow-shares",
        headers=headers(h),
        json={**origin, "recipient_id": str(h.target)},
    )
    assert share.status_code == 201, share.text
    template_path = base + "/workflow-assets/" + template.json()["id"]
    share_path = base + "/workflow-assets/" + share.json()["id"]
    assert h.client.get(share_path).status_code == 404
    assert h.client.get(base + "/workflow-assets", params={"manage": True}).status_code == 200
    h.authenticate(h.target)
    assert h.client.get(share_path).status_code == 200
    assert (
        h.client.post(base + "/workflow-templates", headers=headers(h), json=origin).status_code
        == 403
    )
    key = str(uuid4())
    draft = h.client.post(
        template_path + "/instantiate", headers=headers(h, key), json={"name": "From template"}
    )
    assert draft.status_code == 201, draft.text
    assert draft.json()["id"] not in {origin["workflow_id"], clone.json()["id"]}
    assert (
        h.client.post(
            template_path + "/instantiate", headers=headers(h, key), json={"name": "From template"}
        ).json()["id"]
        == draft.json()["id"]
    )
    h.authenticate(h.owner)
    assert h.client.delete(base + f"/members/{h.target}", headers=h.headers).status_code == 200
    member(h, h.target, "viewer")
    h.authenticate(h.target)
    assert h.client.get(share_path).status_code == 404
    assert (
        h.client.post(
            template_path + "/instantiate", headers=headers(h), json={"name": "Denied"}
        ).status_code
        == 403
    )
    h.authenticate(h.other)
    assert h.client.get(template_path).status_code == 404


def test_external_graph_cannot_be_templated_but_clone_strips_destination(pg_identity):
    h = pg_identity
    h.settings = h.settings.model_copy(
        update={"http_egress_hosts": {h.org: ("reports.example.net",)}}
    )
    h.app.state.identity_settings = h.settings
    graph = entry()
    graph["nodes"].append(node("external", "http.request", url="https://reports.example.net/read"))
    graph["edges"].append(edge("trigger", "event", "external"))
    origin = source(h, graph)
    base = root(h.org)
    assert (
        h.client.post(base + "/workflow-templates", headers=headers(h), json=origin).status_code
        == 422
    )
    clone = h.client.post(
        base + "/workflows/clone",
        headers=headers(h),
        json={**origin, "name": "Portable external draft"},
    )
    assert clone.status_code == 201, clone.text
    assert "reports.example.net" not in clone.text


def test_api_key_scope_expiry_and_revocation(pg_identity):
    h = pg_identity
    origin = source(h)
    base = root(h.org)
    response = h.client.post(
        base + "/workflow-api-keys", headers=headers(h), json={**origin, "name": "Release metadata"}
    )
    assert response.status_code == 201, response.text
    token = response.json()["api_key"]
    key_id = response.json()["grant"]["id"]
    with Session(h.engine) as db, db.begin():
        tenant_context(db, h.org)
        stored = db.get(WorkflowAPIKey, UUID(key_id))
        assert stored.token_hash == digest(token)
    url = base + f"/workflows/{origin['workflow_id']}/versions/{origin['version_id']}/key-access"
    auth = {"Authorization": f"Bearer {token}"}
    assert h.client.get(url, headers=auth).status_code == 401  # mixed credentials
    with TestClient(h.app, base_url="https://testserver") as machine:
        assert machine.get(url, headers=auth).json()["version_id"] == origin["version_id"]
        assert (
            machine.get(url.replace(origin["version_id"], str(uuid4())), headers=auth).status_code
            == 404
        )
        assert (
            machine.get(url.replace(str(h.org), str(h.foreign_org)), headers=auth).status_code
            == 401
        )
        assert machine.get(base, headers=auth).status_code == 401
        assert (
            h.client.delete(base + f"/workflow-api-keys/{key_id}", headers=h.headers).status_code
            == 200
        )
        assert machine.get(url, headers=auth).status_code == 401


def test_account_deletion_preserves_owner_and_revokes_all_sessions(pg_identity):
    h = pg_identity
    path = "/api/v1/auth/account-deletion"
    body = {"confirmation": "delete-my-account"}
    assert h.client.post(path, headers=h.headers, json=body).status_code == 409
    member(h, h.target, "owner", email="delete@example.test")
    h.authenticate(h.target)
    older = {SESSION_COOKIE: h.token}
    h.authenticate(h.target)
    response = h.client.post(path, headers=h.headers, json=body)
    assert response.status_code == 200, response.text
    with TestClient(h.app, base_url="https://testserver", cookies=older) as old_session:
        assert old_session.get("/api/v1/auth/me").status_code == 401
    with Session(h.engine) as db, db.begin():
        user = db.get(User, h.target)
        assert not user.active and user.email is None and user.display_name is None
        assert db.get(Membership, (h.org, h.target)) is None
        assert db.scalar(
            select(IdentityAudit.id).where(IdentityAudit.action == "identity.account_deleted")
        )


def test_inbox_filters_role_initiator_and_policy(pg_identity, monkeypatch):
    h = pg_identity
    run, approval, _ = waiting(h, monkeypatch)
    path = root(h.org) + "/approval-inbox"
    assert h.client.get(path).json() == []
    h.role("approver")
    response = h.client.get(path)
    assert response.status_code == 200, response.text
    assert [row["approval"]["id"] for row in response.json()] == [approval["id"]]
    assert resolve(h, run, approval, digest="0" * 64).status_code == 409
    h.authenticate(h.other)
    assert h.client.get(path).status_code == 404
    h.authenticate(h.owner)
    assert publish_policy(h, "DENY", current=1).status_code == 201
    h.authenticate(h.target)
    assert h.client.get(path).json() == []


def test_postgresql_binds_template_to_exact_tenant_version(pg_identity):
    h = pg_identity
    origin = source(h)
    with pytest.raises(IntegrityError), Session(h.engine) as db, db.begin():
        tenant_context(db, h.foreign_org)
        db.add(
            WorkflowAsset(
                organization_id=h.foreign_org,
                workflow_id=UUID(origin["workflow_id"]),
                version_id=UUID(origin["version_id"]),
                kind="template",
                snapshot={"name": "Foreign"},
                snapshot_hash="0" * 64,
            )
        )
    with Session(h.engine) as db, db.begin():
        rows = db.execute(
            text("""
            SELECT relname, relrowsecurity, relforcerowsecurity FROM pg_class
            WHERE relname IN ('organization_quotas','team_invitations','workflow_assets',
                              'workflow_api_keys') AND relnamespace = current_schema()::regnamespace
        """)
        ).all()
        assert len(rows) == 4 and all(enabled and forced for _, enabled, forced in rows)


def test_webhook_quota_closes_new_admission_but_preserves_deduplication(pg_identity):
    h = pg_identity
    _, trigger = setup(h, "webhook")
    assert set_quota(h, max_active_runs=1).status_code == 200
    accepted = hook(h, trigger)
    assert accepted.status_code == 202, accepted.text
    assert hook(h, trigger).json() == accepted.json()
    assert hook(h, trigger, event="second").status_code == 429


def test_collaboration_expiry_and_legal_hold(pg_identity, monkeypatch):
    h = pg_identity
    member(h, h.target, None, email="Teammate@example.test")
    origin = source(h)
    url = root(h.org)
    invite = issue(h).json()["token"]
    response = h.client.post(
        url + "/workflow-api-keys",
        headers=headers(h),
        json={**origin, "name": "Short-lived key", "expires_in_days": 1},
    )
    assert response.status_code == 201, response.text
    token = response.json()["api_key"]
    future = now() + timedelta(days=32)
    monkeypatch.setattr(assets, "now", lambda: future)
    monkeypatch.setattr(team, "now", lambda: future)
    key_path = (
        url + f"/workflows/{origin['workflow_id']}/versions/{origin['version_id']}/key-access"
    )
    with TestClient(h.app, base_url="https://testserver") as machine:
        assert (
            machine.get(key_path, headers={"Authorization": f"Bearer {token}"}).status_code == 401
        )
    h.authenticate(h.target)
    assert redeem(h, invite).status_code == 404
    with Session(h.engine) as db, db.begin():
        tenant_context(db, h.org)
        policy = enable(db, h)
        counts = preview(db, h.org, at=future).eligible_up_to_batch
        assert counts.collaboration_invitations == counts.collaboration_keys == 1
        policy.legal_hold = True
        db.flush()
        counts = preview(db, h.org, at=future).eligible_up_to_batch
        assert counts.collaboration_invitations == counts.collaboration_keys == 0
