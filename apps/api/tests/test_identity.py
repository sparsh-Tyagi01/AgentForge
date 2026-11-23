from datetime import timedelta
from uuid import uuid4

import pytest
from app.modules.identity.models import IdentityAudit, Membership, ServiceAccount, UserSession
from app.security.identity import SESSION_COOKIE, digest, now
from sqlalchemy import func, select
from sqlalchemy.orm import Session

BASE = "/api/v1"
ROLES = ["owner", "admin", "editor", "viewer", "approver"]


@pytest.mark.parametrize("role", ROLES)
@pytest.mark.parametrize(
    "action",
    [
        "org-read",
        "members-read",
        "org-write",
        "members-write",
        "services-list",
        "services-create",
        "services-revoke",
    ],
)
def test_role_matrix(identity, role, action):
    h = identity
    h.role(role)
    org = f"{BASE}/organizations/{h.org}"
    with Session(h.engine) as db:
        account = ServiceAccount(
            organization_id=h.org,
            name="fixture",
            token_hash=digest(str(uuid4())),
            scopes=["organization:read"],
            expires_at=now() + timedelta(days=1),
        )
        db.add(account)
        db.flush()
        account_id = account.id
        db.commit()
    calls = {
        "org-read": ("GET", org, None),
        "members-read": ("GET", org + "/members", None),
        "org-write": ("PATCH", org, {"name": "Updated"}),
        "members-write": ("PUT", org + f"/members/{h.other}", {"role": "viewer"}),
        "services-list": ("GET", org + "/service-accounts", None),
        "services-create": (
            "POST",
            org + "/service-accounts",
            {"name": "bot", "scopes": ["organization:read"]},
        ),
        "services-revoke": ("DELETE", org + f"/service-accounts/{account_id}", None),
    }
    method, path, body = calls[action]
    response = h.client.request(method, path, json=body, headers=h.headers)
    if action in ["org-read", "members-read"] or role in ["owner", "admin"]:
        assert response.status_code == (201 if action == "services-create" else 200), response.text
    else:
        assert response.status_code == 403, response.text


@pytest.mark.parametrize(
    "method,suffix,body",
    [
        ("GET", "", None),
        ("PATCH", "", {"name": "Attack"}),
        ("GET", "/members", None),
        ("PUT", "/members/{user}", {"role": "owner"}),
        ("DELETE", "/members/{user}", None),
        ("GET", "/service-accounts", None),
        ("POST", "/service-accounts", {"name": "bot", "scopes": ["organization:read"]}),
        ("DELETE", "/service-accounts/{account}", None),
    ],
)
def test_all_tenant_routes_deny_foreign_organization(identity, method, suffix, body):
    h = identity
    path = f"{BASE}/organizations/{h.foreign_org}" + suffix.format(user=h.other, account=uuid4())
    response = h.client.request(
        method, path, json=body, headers={**h.headers, "X-Organization-ID": str(h.org)}
    )
    assert response.status_code == 404, response.text


def test_organization_list_scoped_and_unknown_headers_ignored(identity):
    h = identity
    response = h.client.get(BASE + "/organizations", headers={"X-Tenant-ID": str(h.foreign_org)})
    assert [row["id"] for row in response.json()] == [str(h.org)]


@pytest.mark.parametrize(
    "path",
    [
        "/auth/me",
        "/auth/sessions",
        "/organizations",
        "/organizations/00000000-0000-0000-0000-000000000000",
        "/organizations/00000000-0000-0000-0000-000000000000/members",
        "/organizations/00000000-0000-0000-0000-000000000000/service-accounts",
    ],
)
def test_protected_reads_require_authentication(identity, path):
    identity.client.cookies.clear()
    assert (
        identity.client.get(
            BASE + path, headers={"X-Organization-ID": str(identity.org)}
        ).status_code
        == 401
    )


@pytest.mark.parametrize(
    "headers",
    [
        {},
        {"Origin": "https://evil.test", "X-CSRF-Token": "bad"},
        {"Origin": "https://testserver", "X-CSRF-Token": "bad"},
    ],
)
def test_csrf(identity, headers):
    response = identity.client.patch(
        f"{BASE}/organizations/{identity.org}", json={"name": "Attack"}, headers=headers
    )
    assert response.status_code == 403


def test_last_owner_and_admin_escalation(identity):
    h = identity
    path = f"{BASE}/organizations/{h.org}/members/"
    assert h.client.delete(path + str(h.owner), headers=h.headers).status_code == 409
    assert (
        h.client.put(path + str(h.owner), json={"role": "viewer"}, headers=h.headers).status_code
        == 409
    )
    assert (
        h.client.put(path + str(h.target), json={"role": "admin"}, headers=h.headers).status_code
        == 200
    )
    h.authenticate(h.target)
    for user, role in [(h.target, "owner"), (h.owner, "viewer"), (h.other, "admin")]:
        assert (
            h.client.put(path + str(user), json={"role": role}, headers=h.headers).status_code
            == 403
        )
    assert h.client.delete(path + str(h.owner), headers=h.headers).status_code == 403


def test_membership_revocation_takes_effect_on_next_request(identity):
    h = identity
    h.role("viewer")
    with Session(h.engine) as db:
        db.delete(db.get(Membership, (h.org, h.target)))
        db.commit()
    assert h.client.get(f"{BASE}/organizations/{h.org}").status_code == 404


def test_org_creation_idempotency_and_strict_payload(identity):
    h = identity
    first = h.client.post(BASE + "/organizations", json={"name": "New"}, headers=h.headers)
    second = h.client.post(BASE + "/organizations", json={"name": "New"}, headers=h.headers)
    assert first.status_code == second.status_code == 201
    assert first.json() == second.json()
    assert (
        h.client.post(
            BASE + "/organizations", json={"name": "Different"}, headers=h.headers
        ).status_code
        == 409
    )
    for body in [{"name": " "}, {"name": "x", "organization_id": str(h.foreign_org)}, {"name": 1}]:
        assert (
            h.client.post(BASE + "/organizations", json=body, headers=h.headers).status_code == 422
        )
    with Session(h.engine) as db:
        assert (
            db.scalar(
                select(func.count())
                .select_from(IdentityAudit)
                .where(IdentityAudit.action == "organization.created")
            )
            == 1
        )


def test_session_scope_expiry_and_revocation(identity):
    h = identity
    owner_session = h.session_id
    assert h.client.get(BASE + "/auth/me").json()["user"]["id"] == str(h.owner)
    h.authenticate(h.other)
    assert (
        h.client.delete(f"{BASE}/auth/sessions/{owner_session}", headers=h.headers).status_code
        == 404
    )
    rows = h.client.get(BASE + "/auth/sessions").json()
    assert all(row["id"] != str(owner_session) for row in rows)
    assert h.client.post(BASE + "/auth/logout", headers=h.headers).status_code == 200
    assert h.client.get(BASE + "/auth/me").status_code == 401
    h.authenticate(h.owner)
    with Session(h.engine) as db:
        db.get(UserSession, h.session_id).expires_at = now() - timedelta(seconds=1)
        db.commit()
    assert h.client.get(BASE + "/auth/me").status_code == 401


def test_service_account_scope_tenant_expiry_and_once_only_secret(identity):
    h = identity
    path = f"{BASE}/organizations/{h.org}/service-accounts"
    body = {"name": "reader", "scopes": ["organization:read"]}
    issued = h.client.post(path, json=body, headers=h.headers)
    assert issued.status_code == 201, issued.text
    token = issued.json()["api_key"]
    account_id = issued.json()["account"]["id"]
    assert h.client.post(path, json=body, headers=h.headers).status_code == 409
    assert token not in h.client.get(path).text
    with Session(h.engine) as db:
        assert db.scalar(
            select(ServiceAccount.token_hash).where(
                ServiceAccount.id == __import__("uuid").UUID(account_id)
            )
        ) == digest(token)
    saved_cookie = h.token
    h.client.cookies.clear()
    bearer = {"Authorization": "Bearer " + token}
    assert h.client.get(f"{BASE}/organizations/{h.org}", headers=bearer).status_code == 200
    assert h.client.get(f"{BASE}/organizations/{h.foreign_org}", headers=bearer).status_code == 404
    assert h.client.get(f"{BASE}/organizations/{h.org}/members", headers=bearer).status_code == 403
    assert h.client.get(BASE + "/auth/me", headers=bearer).status_code == 403
    assert (
        h.client.post(
            BASE + "/organizations", json={"name": "bot-escalation"}, headers=bearer
        ).status_code
        == 403
    )
    h.client.cookies.set(SESSION_COOKIE, saved_cookie, domain="testserver.local", path="/")
    assert h.client.get(f"{BASE}/organizations/{h.org}", headers=bearer).status_code == 401
    assert h.client.delete(path + "/" + account_id, headers=h.headers).status_code == 200
    h.client.cookies.clear()
    assert h.client.get(f"{BASE}/organizations/{h.org}", headers=bearer).status_code == 401


@pytest.mark.parametrize(
    "body",
    [
        {"name": "x", "scopes": ["members:write"]},
        {"name": "x", "scopes": []},
        {"name": "x", "scopes": ["organization:read"], "expires_in_days": 91},
        {"name": "x", "scopes": ["organization:read"], "expires_in_days": True},
    ],
)
def test_invalid_service_grants(identity, body):
    assert (
        identity.client.post(
            f"{BASE}/organizations/{identity.org}/service-accounts",
            json=body,
            headers=identity.headers,
        ).status_code
        == 422
    )


def test_foreign_account_id_under_authorized_organization(identity):
    h = identity
    with Session(h.engine) as db:
        account = ServiceAccount(
            organization_id=h.foreign_org,
            name="foreign",
            token_hash=digest("foreign"),
            scopes=["organization:read"],
            expires_at=now() + timedelta(days=1),
        )
        db.add(account)
        db.flush()
        account_id = account.id
        db.commit()
    assert (
        h.client.delete(
            f"{BASE}/organizations/{h.org}/service-accounts/{account_id}", headers=h.headers
        ).status_code
        == 404
    )


@pytest.mark.parametrize(
    "method,path,body",
    [
        ("POST", "/auth/logout", None),
        ("POST", "/auth/logout-all", None),
        ("DELETE", "/auth/sessions/{session}", None),
        ("POST", "/organizations", {"name": "x"}),
        ("PATCH", "/organizations/{org}", {"name": "x"}),
        ("PUT", "/organizations/{org}/members/{user}", {"role": "owner"}),
        ("DELETE", "/organizations/{org}/members/{user}", None),
        (
            "POST",
            "/organizations/{org}/service-accounts",
            {"name": "x", "scopes": ["organization:read"]},
        ),
        ("DELETE", "/organizations/{org}/service-accounts/{account}", None),
    ],
)
def test_protected_mutations_require_authentication(identity, method, path, body):
    h = identity
    h.client.cookies.clear()
    path = path.format(org=h.org, user=h.target, session=h.session_id, account=uuid4())
    response = h.client.request(method, BASE + path, json=body, headers=h.headers)
    assert response.status_code == 401, response.text


def test_service_expiry_and_live_scope_changes(identity):
    h = identity
    token = "af_sa_" + h.token
    with Session(h.engine) as db:
        account = ServiceAccount(
            organization_id=h.org,
            name="fixture",
            token_hash=digest(token),
            scopes=["members:read"],
            expires_at=now() + timedelta(days=1),
        )
        db.add(account)
        db.flush()
        id = account.id
        db.commit()
    h.client.cookies.clear()
    headers = {"Authorization": "Bearer " + token}
    assert h.client.get(f"{BASE}/organizations/{h.org}/members", headers=headers).status_code == 200
    with Session(h.engine) as db:
        account = db.get(ServiceAccount, id)
        account.scopes = ["organization:read"]
        db.commit()
    assert h.client.get(f"{BASE}/organizations/{h.org}/members", headers=headers).status_code == 403
    with Session(h.engine) as db:
        db.get(ServiceAccount, id).expires_at = now() - timedelta(seconds=1)
        db.commit()
    assert h.client.get(f"{BASE}/organizations/{h.org}", headers=headers).status_code == 401


def test_inactive_users_are_denied(identity):
    from app.modules.identity.models import User

    h = identity
    with Session(h.engine) as db:
        db.get(User, h.owner).active = False
        db.commit()
    assert h.client.get(BASE + "/auth/me").status_code == 401


def test_commit_failure_never_returns_success_or_partial_audit(identity, monkeypatch, capsys):
    from sqlalchemy.exc import OperationalError

    h = identity

    def fail_commit(self):
        raise OperationalError("commit", None, RuntimeError("sensitive-driver-data"))

    monkeypatch.setattr(Session, "commit", fail_commit)
    response = h.client.patch(
        f"{BASE}/organizations/{h.org}", json={"name": "Uncommitted"}, headers=h.headers
    )
    assert response.status_code == 503, response.text
    assert "sensitive-driver-data" not in response.text + capsys.readouterr().err
    from app.modules.identity.models import Organization

    with Session(h.engine) as db:
        assert db.get(Organization, h.org).name == "A"
        assert db.scalar(select(func.count()).select_from(IdentityAudit)) == 0


def test_idempotency_replay_is_reauthorized(identity):
    h = identity
    response = h.client.post(
        BASE + "/organizations", json={"name": "Transferred"}, headers=h.headers
    )
    org = response.json()["id"]
    assert response.status_code == 201
    assert (
        h.client.put(
            f"{BASE}/organizations/{org}/members/{h.other}",
            json={"role": "owner"},
            headers=h.headers,
        ).status_code
        == 200
    )
    assert (
        h.client.delete(
            f"{BASE}/organizations/{org}/members/{h.owner}", headers=h.headers
        ).status_code
        == 200
    )
    assert (
        h.client.post(
            BASE + "/organizations", json={"name": "Transferred"}, headers=h.headers
        ).status_code
        == 404
    )


def test_logout_all_only_revokes_the_authenticated_users_sessions(identity):
    h = identity
    h.authenticate(h.other)
    other_token = h.token
    other_session = h.session_id
    h.authenticate(h.owner)
    assert h.client.post(BASE + "/auth/logout-all", headers=h.headers).status_code == 200
    with Session(h.engine) as db:
        assert db.get(UserSession, other_session).revoked_at is None
        assert all(
            row.revoked_at is not None
            for row in db.scalars(select(UserSession).where(UserSession.user_id == h.owner))
        )
    assert h.client.get(
        BASE + "/auth/me", headers={"Cookie": SESSION_COOKIE + "=" + other_token}
    ).json()["user"]["id"] == str(h.other)


def test_membership_audit_records_transition_and_request_id(identity):
    h = identity
    path = f"{BASE}/organizations/{h.org}/members/{h.target}"
    first = h.client.put(path, json={"role": "editor"}, headers=h.headers)
    second = h.client.put(path, json={"role": "viewer"}, headers=h.headers)
    assert first.status_code == second.status_code == 200
    with Session(h.engine) as db:
        change = db.scalar(
            select(IdentityAudit).where(IdentityAudit.action == "membership.updated")
        )
        assert change.actor_id == h.owner and change.organization_id == h.org
        assert change.details == {"previous_role": "editor", "role": "viewer"}
        assert change.request_id == second.headers["X-Request-ID"]
