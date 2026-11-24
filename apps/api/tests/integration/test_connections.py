import json
import subprocess
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit
from uuid import UUID, uuid4

import httpx
import pytest
from app.core.config import Settings
from app.modules.identity.models import IdentityAudit, Membership, UserSession
from app.modules.identity.oidc import challenge
from app.modules.integrations.provider import CALLBACK_PATH, GMAIL
from app.modules.integrations.vault import CredentialVault
from app.modules.lifecycle.service import tenant_context
from app.modules.persistence.models import Connection, IntegrationAuthorization
from app.security.identity import derive, digest, now
from botocore.exceptions import ClientError, EndpointConnectionError
from sqlalchemy import select, text, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session
from test_integration_adapters import CLIENT, KMS, TOKENS

pytestmark = pytest.mark.integration
PRIVATE_EMAIL = "private-account@example.org"
PRIVATE_CODE = "private-authorization-code"


class FakeSecretsManager:
    def __init__(self):
        self.secrets = {}
        self.calls = []
        self.lose_next_write_response = False
        self.fail_delete = False
        self.fail_create = False

    def create_secret(self, Name, KmsKeyId, ClientRequestToken, SecretString):
        assert KmsKeyId == KMS
        self.calls.append(("create", Name, ClientRequestToken))
        if self.fail_create:
            raise EndpointConnectionError(endpoint_url="private-vault-url")
        assert Name not in self.secrets
        self.secrets[Name] = {ClientRequestToken: SecretString}
        return {"VersionId": ClientRequestToken}

    def put_secret_value(self, SecretId, ClientRequestToken, SecretString):
        self.calls.append(("write", SecretId, ClientRequestToken))
        self.secrets[SecretId][ClientRequestToken] = SecretString
        if self.lose_next_write_response:
            self.lose_next_write_response = False
            raise EndpointConnectionError(endpoint_url="private-vault-url")
        return {"VersionId": ClientRequestToken}

    def get_secret_value(self, SecretId, VersionId):
        self.calls.append(("get", SecretId, VersionId))
        try:
            return {"VersionId": VersionId, "SecretString": self.secrets[SecretId][VersionId]}
        except KeyError:
            raise ClientError(
                {"Error": {"Code": "ResourceNotFoundException", "Message": "private-vault-error"}},
                "GetSecretValue",
            ) from None

    def delete_secret(self, SecretId, RecoveryWindowInDays):
        assert RecoveryWindowInDays == 7
        self.calls.append(("delete", SecretId, None))
        if self.fail_delete:
            raise EndpointConnectionError(endpoint_url="private-vault-url")
        self.secrets.pop(SecretId, None)
        return {}


class Harness:
    def __init__(self, identity):
        self.identity = identity
        self.client = identity.client
        self.url = self.organization_url(identity.org)
        self.sdk = FakeSecretsManager()
        self.vault = CredentialVault("af-test", KMS, self.sdk)
        self.provider_calls = []
        self.refresh_http_failure = None
        self.revoke_http_failure = None
        self.test_http_failure = None
        self.profile = PRIVATE_EMAIL
        self.settings = Settings.model_validate(
            {
                **identity.settings.model_dump(),
                "vault_region": "us-east-1",
                "vault_kms_key_arn": KMS,
                "vault_namespace": "af-test",
                "integration_account_key": "k" * 48,
                "gmail_oauth_clients": {identity.org: CLIENT},
            }
        )
        identity.app.state.identity_settings = self.settings
        identity.app.state.integration_transport = httpx.MockTransport(self.provider_request)
        identity.app.state.credential_vault = self.vault

    @staticmethod
    def organization_url(org):
        return f"/api/v1/organizations/{org}/connections"

    def provider_request(self, request):
        path = request.url.path
        data = parse_qs(request.content.decode())
        if path.endswith("/profile"):
            self.provider_calls.append("profile")
            assert request.headers["Authorization"].startswith("Bearer access-")
            if self.test_http_failure is not None:
                return self.test_http_failure
            return httpx.Response(200, json={"emailAddress": self.profile})
        if path == "/revoke":
            self.provider_calls.append("revoke")
            assert data["token"][0].startswith("refresh-")
            if self.revoke_http_failure is not None:
                return self.revoke_http_failure
            return httpx.Response(200)
        assert path == "/token"
        assert data["client_secret"] == [CLIENT["client_secret"]]
        if data["grant_type"] == ["authorization_code"]:
            self.provider_calls.append("exchange")
            assert data["code"] == [PRIVATE_CODE]
            assert data["code_verifier"] == [derive(self.settings, "integration-pkce", self.state)]
            return httpx.Response(200, json=TOKENS)
        assert data["grant_type"] == ["refresh_token"]
        assert data["refresh_token"] == [TOKENS["refresh_token"]]
        self.provider_calls.append("refresh")
        if self.refresh_http_failure is not None:
            return self.refresh_http_failure
        return httpx.Response(
            200,
            json={**TOKENS, "access_token": "access-rotated", "refresh_token": "refresh-rotated"},
        )

    def start(self, *, new=False):
        headers = dict(self.identity.headers)
        if new:
            headers["Idempotency-Key"] = uuid4().hex
        response = self.client.post(self.url + "/providers/gmail/authorize", headers=headers)
        assert response.status_code == 200, response.text
        values = response.json()
        parameters = parse_qs(urlsplit(values["authorization_url"]).query)
        self.state = parameters["state"][0]
        expected = challenge(derive(self.settings, "integration-pkce", self.state))
        assert parameters["code_challenge"] == [expected]
        self.connection_id = UUID(values["connection_id"])
        return response

    def callback(self, state=None, **params):
        return self.client.get(
            CALLBACK_PATH,
            params={"state": state or self.state, **(params or {"code": PRIVATE_CODE})},
        )

    def activate(self):
        self.start(new=True)
        response = self.callback()
        assert response.status_code == 303, response.text
        return response

    def mutate(self, operation, *, headers=None, url=None):
        return self.client.post(
            f"{url or self.url}/{self.connection_id}/{operation}",
            headers=self.identity.headers if headers is None else headers,
        )

    def metadata(self):
        response = self.client.get(f"{self.url}/{self.connection_id}")
        assert response.status_code == 200, response.text
        return response.json()

    def inspect(self):
        with Session(self.identity.engine) as db:
            tenant_context(db, self.identity.org)
            return db.get(Connection, self.connection_id)


@pytest.fixture
def integration(pg_identity):
    return Harness(pg_identity)


def test_authorize_callback_refresh_probe_and_revoke_keep_secrets_server_side(integration, capsys):
    h = integration
    assert h.client.get(h.url + "/providers").json()[0]["enabled"] is True
    start = h.start()
    assert h.start().json() == start.json()
    callback = h.callback()
    assert callback.status_code == 303
    assert callback.headers["location"] == f"/workflows?org={h.identity.org}"
    assert callback.headers["cache-control"] == "no-store"
    assert callback.headers["referrer-policy"] == "no-referrer"
    assert h.callback().status_code == 409
    assert h.provider_calls == ["exchange", "profile"]
    assert h.metadata()["granted_scopes"] == list(GMAIL.scopes)

    first = h.inspect()
    assert first.credential_version == first.id
    assert first.credential_ref.startswith("secret://")
    refresh = h.mutate("refresh")
    assert refresh.status_code == 200
    assert not refresh.json()["refresh_pending"]
    changed = h.inspect()
    assert changed.credential_version != first.credential_version
    assert h.mutate("refresh").status_code == 200
    assert h.provider_calls.count("refresh") == 1
    assert h.mutate("test").json() == {"status": "ok"}

    revoked = h.mutate("revoke")
    assert revoked.status_code == 200
    assert revoked.json()["status"] == "REVOKED"
    assert not revoked.json()["cleanup_pending"]
    assert not revoked.json()["revocation_unconfirmed"]
    call_counts = (len(h.provider_calls), len(h.sdk.calls))
    assert h.mutate("revoke").json() == revoked.json()
    assert h.mutate("refresh").status_code == h.mutate("test").status_code == 409
    assert (len(h.provider_calls), len(h.sdk.calls)) == call_counts
    assert not h.sdk.secrets
    assert h.inspect().credential_ref is None

    with Session(h.identity.engine) as db:
        tenant_context(db, h.identity.org)
        events = list(
            db.scalars(select(IdentityAudit).where(IdentityAudit.resource_id == h.connection_id))
        )
        actions = {event.action for event in events}
        assert all(event.request_id and event.organization_id == h.identity.org for event in events)
        assert {
            "connection.authorization_claimed",
            "connection.activated",
            "connection.refreshed",
            "connection.revoked_locally",
            "connection.vault_retired",
            "connection.test_passed",
        } <= actions
        payload = db.execute(
            text("SELECT to_jsonb(c)::text FROM connections c WHERE id = :id"),
            {"id": h.connection_id},
        ).scalar_one()
    diagnostics = (
        refresh.text
        + revoked.text
        + callback.text
        + start.text
        + payload
        + capsys.readouterr().err
        + json.dumps([event.details for event in events], default=str)
    )
    for secret in (
        CLIENT["client_secret"],
        PRIVATE_EMAIL,
        PRIVATE_CODE,
        TOKENS["access_token"],
        TOKENS["refresh_token"],
        "access-rotated",
        "refresh-rotated",
        "private-vault-url",
    ):
        assert secret not in diagnostics
    assert first.credential_ref not in refresh.text + revoked.text + start.text


def test_callback_rejects_wrong_session_cross_tenant_expiry_and_ambiguous_queries(integration):
    h = integration
    h.start()
    state = h.state
    assert h.callback(state="not-state").status_code == 422
    assert (
        h.client.get(
            CALLBACK_PATH, params=[("state", state), ("code", PRIVATE_CODE), ("code", "duplicate")]
        ).status_code
        == 422
    )
    assert h.callback(code=PRIVATE_CODE, error="unsafe").status_code == 422
    assert h.callback(state=h.identity.foreign_org.hex + state[32:]).status_code == 404
    h.identity.authenticate(h.identity.other)
    assert h.callback().status_code == 404
    h.identity.authenticate(h.identity.owner)
    assert h.callback().status_code == 409
    assert not h.provider_calls

    h.start(new=True)
    # Choose an application time after the immutable OAuth expiry without altering the DB binding.
    with Session(h.identity.engine) as db:
        tenant_context(db, h.identity.org)
        row = db.scalar(
            select(IntegrationAuthorization).where(
                IntegrationAuthorization.connection_id == h.connection_id
            )
        )
        assert row.consumed_at is None
    with patch("app.modules.integrations.routes.now", return_value=now() + timedelta(minutes=11)):
        assert h.callback().status_code == 409
    assert not h.provider_calls
    assert h.callback(error="access_denied").status_code == 409
    assert h.callback().status_code == 409
    assert h.metadata()["status"] == "EXPIRED"


def test_admin_role_csrf_and_foreign_connection_checks(integration):
    h = integration
    h.activate()
    foreign = h.organization_url(h.identity.foreign_org)
    for route in (foreign, foreign + "/providers", f"{foreign}/{h.connection_id}"):
        assert h.client.get(route).status_code == 404
    assert h.mutate("test", url=foreign).status_code == 404
    assert h.mutate("test", headers={}).status_code == 403
    assert h.client.get(h.url + "?limit=101").status_code == 422
    assert h.client.get(h.url + "?after=bad").status_code == 422
    assert (
        h.client.post(
            h.url + "/providers/unregistered/authorize", headers=h.identity.headers
        ).status_code
        == 422
    )

    h.identity.role("editor")
    assert h.client.get(h.url).status_code == 403
    assert h.mutate("test").status_code == 403
    assert h.mutate("revoke").status_code == 403
    h.identity.authenticate(h.identity.other)
    assert h.client.get(f"{foreign}/{h.connection_id}").status_code == 404
    assert h.mutate("refresh", url=foreign).status_code == 404
    assert h.client.get(foreign + "/providers").json()[0]["enabled"] is False
    assert (
        h.client.post(
            foreign + "/providers/gmail/authorize", headers=h.identity.headers
        ).status_code
        == 503
    )
    assert h.provider_calls == ["exchange", "profile"]


def test_provider_rejects_refresh_and_access_probe_fails_closed(integration):
    h = integration
    h.activate()
    h.test_http_failure = httpx.Response(401, text="private provider account")
    assert h.mutate("test").status_code == 409
    assert h.metadata()["status"] == "EXPIRED"
    h.refresh_http_failure = httpx.Response(400, json={"error": "invalid_grant"})
    rejected = h.mutate("refresh")
    assert rejected.status_code == 409
    assert "invalid_grant" not in rejected.text
    assert not h.metadata()["refresh_pending"]
    assert h.metadata()["reauthorization_required"]
    assert h.mutate("refresh").status_code == 409
    assert h.mutate("test").status_code == 409
    assert h.provider_calls == ["exchange", "profile", "profile", "refresh"]


def test_refresh_recovers_after_vault_write_acknowledgment_is_lost(integration):
    h = integration
    h.activate()
    h.sdk.lose_next_write_response = True
    assert h.mutate("refresh").status_code == 503
    interrupted = h.inspect()
    assert interrupted.refresh_operation_id is not None
    assert interrupted.credential_version == interrupted.id
    assert h.mutate("test").status_code == 409
    assert h.mutate("refresh").status_code == 200
    assert h.inspect().credential_version == interrupted.refresh_operation_id
    assert h.inspect().refresh_operation_id is None
    assert h.provider_calls.count("refresh") == 1
    assert h.mutate("test").status_code == 200


def test_unknown_refresh_outcome_stays_fenced_and_revocation_cleanup_retries(integration):
    h = integration
    h.activate()
    h.refresh_http_failure = httpx.Response(502)
    assert h.mutate("refresh").status_code == 503
    assert h.mutate("refresh").status_code == 409
    assert h.mutate("test").status_code == 409
    assert h.provider_calls.count("refresh") == 1

    h.revoke_http_failure = httpx.Response(503)
    assert h.mutate("revoke").status_code == 503
    assert h.metadata()["status"] == "REVOKED"
    assert h.metadata()["cleanup_pending"]
    calls = len(h.provider_calls), len(h.sdk.calls)
    assert h.mutate("test").status_code == h.mutate("refresh").status_code == 409
    assert calls == (len(h.provider_calls), len(h.sdk.calls))

    h.revoke_http_failure = None
    h.sdk.fail_delete = True
    assert h.mutate("revoke").status_code == 503
    assert h.provider_calls.count("revoke") == 2
    h.sdk.fail_delete = False
    assert h.mutate("revoke").json()["revocation_unconfirmed"]
    assert not h.metadata()["cleanup_pending"]
    assert h.provider_calls.count("revoke") == 2


def test_callback_is_single_use_under_concurrent_requests(integration):
    h = integration
    h.start()
    with ThreadPoolExecutor(max_workers=2) as pool:
        statuses = list(pool.map(lambda _: h.callback().status_code, range(2)))
    assert sorted(statuses) == [303, 409]
    assert h.provider_calls.count("exchange") == 1


def test_callback_vault_failure_cannot_activate_or_replay(integration):
    h = integration
    h.start()
    h.sdk.fail_create = True
    failure = h.callback()
    assert failure.status_code == 503
    assert PRIVATE_CODE not in failure.text
    assert h.callback().status_code == 409
    assert h.inspect().credential_version is None
    assert h.mutate("test").status_code == 409
    assert h.mutate("revoke").json()["revocation_unconfirmed"]


def test_duplicate_account_cannot_create_another_live_vault_binding(integration):
    h = integration
    h.activate()
    original = h.connection_id
    h.start(new=True)
    assert h.callback().status_code == 409
    assert h.inspect().credential_version is None
    assert len(h.sdk.secrets) == 1
    listed = h.client.get(h.url + "?limit=1").json()
    assert len(listed["connections"]) == 1
    remaining = h.client.get(h.url, params={"limit": 1, "after": listed["next_cursor"]}).json()
    assert remaining["next_cursor"] is None
    assert {listed["connections"][0]["id"], remaining["connections"][0]["id"]} == {
        str(h.connection_id),
        str(original),
    }
    h.connection_id = original
    assert h.mutate("test").status_code == 200


def test_oauth_database_constraints_and_safe_downgrade(integration, migration_database):
    h = integration
    engine, env, root = migration_database
    h.activate()
    with Session(engine) as db, db.begin():
        with pytest.raises(IntegrityError), db.begin_nested():
            db.add(
                IntegrationAuthorization(
                    organization_id=h.identity.foreign_org,
                    connection_id=h.connection_id,
                    session_id=h.identity.session_id,
                    state_hash=digest("foreign"),
                    request_hash=digest("foreign request"),
                    expires_at=now() + timedelta(minutes=10),
                )
            )
            db.flush()
        with pytest.raises(IntegrityError), db.begin_nested():
            db.execute(
                update(IntegrationAuthorization)
                .where(IntegrationAuthorization.connection_id == h.connection_id)
                .values(session_id=uuid4())
            )
        with pytest.raises(IntegrityError), db.begin_nested():
            db.execute(
                update(IntegrationAuthorization)
                .where(IntegrationAuthorization.connection_id == h.connection_id)
                .values(consumed_at=None)
            )
        with pytest.raises(IntegrityError), db.begin_nested():
            db.execute(
                update(Connection)
                .where(Connection.id == h.connection_id)
                .values(credential_version=None)
            )
        assert db.scalar(
            text(
                "SELECT relforcerowsecurity FROM pg_class "
                "WHERE oid = 'integration_authorizations'::regclass"
            )
        )
    runner = ["alembic", "-c", "apps/api/alembic.ini", "downgrade", "0008_run_timeline"]
    blocked = subprocess.run(runner, cwd=root, env=env, capture_output=True, text=True, timeout=30)
    assert blocked.returncode != 0
    assert "Retire managed OAuth connections before downgrading" in blocked.stderr
    assert h.mutate("revoke").status_code == 200
    with Session(engine) as db, db.begin():
        with pytest.raises(IntegrityError), db.begin_nested():
            db.execute(
                update(Connection)
                .where(Connection.id == h.connection_id)
                .values(
                    status="EXPIRED",
                    revoked_at=None,
                    provider_revoke_resolved_at=None,
                    vault_retired_at=None,
                )
            )
    subprocess.run(
        runner, cwd=root, env=env, capture_output=True, text=True, timeout=30, check=True
    )
    with engine.connect() as db:
        assert db.scalar(text("SELECT to_regclass('integration_authorizations')")) is None
        assert db.scalar(text("SELECT version_num FROM alembic_version")) == "0008_run_timeline"


def test_revoked_session_rechecked_before_exchange(integration):
    h = integration
    h.start()
    with Session(h.identity.engine) as db, db.begin():
        db.execute(
            update(UserSession)
            .where(UserSession.id == h.identity.session_id)
            .values(revoked_at=now())
        )
    assert h.callback().status_code == 401
    assert not h.provider_calls


@pytest.mark.parametrize("role", ["admin", "editor", "viewer", "approver"])
def test_management_role_matrix(integration, role):
    h = integration
    h.identity.role(role)
    expected = 200 if role == "admin" else 403
    assert h.client.get(h.url + "/providers").status_code == expected
    assert h.client.get(h.url).status_code == expected
    started = h.client.post(h.url + "/providers/gmail/authorize", headers=h.identity.headers)
    assert started.status_code == expected
    assert not h.provider_calls


def test_callback_cannot_exchange_after_role_demotion(integration):
    h = integration
    h.identity.role("admin")
    h.start()
    with Session(h.identity.engine) as db, db.begin():
        db.execute(
            update(Membership)
            .where(
                Membership.organization_id == h.identity.org,
                Membership.user_id == h.identity.target,
            )
            .values(role="viewer")
        )
    assert h.callback().status_code == 403
    assert not h.provider_calls


def test_vault_resolver_rejects_a_mismatched_locator_before_reaching_aws(integration):
    h = integration
    h.activate()
    foreign_ref = h.vault.reference(h.identity.foreign_org, h.connection_id)
    with Session(h.identity.engine) as db, db.begin():
        tenant_context(db, h.identity.org)
        db.execute(
            update(Connection)
            .where(Connection.id == h.connection_id)
            .values(credential_ref=foreign_ref)
        )
    calls = (len(h.sdk.calls), len(h.provider_calls))
    assert h.mutate("test").status_code == 503
    assert h.mutate("refresh").status_code == 503
    assert calls == (len(h.sdk.calls), len(h.provider_calls))


def test_authorization_start_rate_limit_does_not_count_idempotent_retries(integration):
    h = integration
    first = h.start()
    for _ in range(19):
        h.start(new=True)
    limited = h.client.post(
        h.url + "/providers/gmail/authorize",
        headers={**h.identity.headers, "Idempotency-Key": uuid4().hex},
    )
    assert limited.status_code == 429 and "error" in limited.json()
    assert h.start().json() == first.json()
    assert not h.provider_calls
