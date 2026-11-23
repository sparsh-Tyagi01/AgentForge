import pytest
from app.modules.identity.models import IdentityAudit, Membership, UserSession
from app.security.identity import digest
from sqlalchemy import select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session
from test_identity import (
    test_all_tenant_routes_deny_foreign_organization as tenant_assertion,
)
from test_identity import (
    test_role_matrix as role_assertion,
)
from test_oidc import complete

pytestmark = pytest.mark.integration


@pytest.mark.parametrize("role", ["owner", "admin", "editor", "viewer", "approver"])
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
def test_postgres_role_matrix(pg_identity, role, action):
    role_assertion(pg_identity, role, action)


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
def test_postgres_cross_tenant(pg_identity, method, suffix, body):
    tenant_assertion(pg_identity, method, suffix, body)


def test_postgres_provider_flow_and_audit(pg_identity):
    h = pg_identity
    state = h.flow()
    assert complete(h, state).status_code == 302
    assert complete(h, state).status_code == 401
    with Session(h.engine) as db:
        assert (
            db.scalar(
                select(UserSession).where(UserSession.token_hash == digest(h.token))
            ).revoked_at
            is not None
        )
        record = db.scalar(select(IdentityAudit).where(IdentityAudit.action == "identity.login"))
        record_id = record.id
    with pytest.raises(IntegrityError), h.engine.begin() as connection:
        connection.execute(
            text("UPDATE identity_audit_logs SET action=:action WHERE id=:id"),
            {"action": "tampered", "id": record_id},
        )
    with pytest.raises(IntegrityError), Session(h.engine) as db:
        db.delete(db.get(Membership, (h.org, h.owner)))
        db.commit()


def test_concurrent_last_owner_changes_serialize(pg_identity):
    from concurrent.futures import ThreadPoolExecutor
    from datetime import timedelta
    from threading import Barrier

    from app.security.identity import SESSION_COOKIE, derive, now, random_token
    from fastapi.testclient import TestClient

    h = pg_identity
    response = h.client.put(
        f"/api/v1/organizations/{h.org}/members/{h.target}",
        json={"role": "owner"},
        headers=h.headers,
    )
    assert response.status_code == 200, response.text
    token = random_token()
    with Session(h.engine) as db:
        db.add(
            UserSession(
                user_id=h.target, token_hash=digest(token), expires_at=now() + timedelta(hours=1)
            )
        )
        db.commit()
    barrier = Barrier(2)

    def remove_own(user, credential):
        with TestClient(h.app, base_url="https://testserver") as client:
            barrier.wait(timeout=10)
            return client.delete(
                f"/api/v1/organizations/{h.org}/members/{user}",
                headers={
                    "Cookie": SESSION_COOKIE + "=" + credential,
                    "Origin": "https://testserver",
                    "X-CSRF-Token": derive(h.settings, "csrf", credential),
                },
            ).status_code

    with ThreadPoolExecutor(max_workers=2) as pool:
        first = pool.submit(remove_own, h.owner, h.token)
        second = pool.submit(remove_own, h.target, token)
        assert sorted([first.result(timeout=15), second.result(timeout=15)]) == [200, 409]
    with Session(h.engine) as db:
        assert (
            len(
                list(
                    db.scalars(
                        select(Membership).where(
                            Membership.organization_id == h.org, Membership.role == "owner"
                        )
                    )
                )
            )
            == 1
        )
