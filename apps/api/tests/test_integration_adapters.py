import json
from datetime import timedelta
from urllib.parse import parse_qs, urlsplit
from uuid import uuid4

import boto3
import httpx
import pytest
from app.core.config import GmailClientSettings, Settings
from app.modules.identity.oidc import challenge
from app.modules.integrations.provider import (
    GMAIL,
    GmailOAuth,
    GrantRejected,
    ProviderUnavailable,
)
from app.modules.integrations.vault import CredentialVault, MissingCredential, VaultUnavailable
from app.security.identity import now
from botocore.stub import Stubber
from pydantic import ValidationError

KMS = "arn:aws:kms:us-east-1:123456789012:key/11111111-2222-3333-4444-555555555555"
CLIENT = {"client_id": "123-test.apps.googleusercontent.com", "client_secret": "client-test-only"}
TOKENS = {
    "access_token": "access-test-only",
    "refresh_token": "refresh-test-only",
    "token_type": "Bearer",
    "scope": GMAIL.scopes[0],
    "expires_in": 3600,
}


def gmail(handler):
    return GmailOAuth(
        GmailClientSettings.model_validate(CLIENT), "https://app.test", httpx.MockTransport(handler)
    )


def test_real_adapter_pkce_token_refresh_and_revoke_requests():
    def respond(request):
        assert request.url.scheme == "https"
        if request.url.host == "gmail.googleapis.com":
            assert request.url.path == "/gmail/v1/users/me/profile"
            assert request.headers["Authorization"] == "Bearer access-new"
            return httpx.Response(200, json={"emailAddress": "Account@Example.org"})
        assert request.url.host == "oauth2.googleapis.com"
        assert not request.url.query
        form = {k: v[0] for k, v in parse_qs(request.content.decode()).items()}
        if request.url.path == "/revoke":
            assert form == {"token": TOKENS["refresh_token"]}
            return httpx.Response(200)
        assert all(form[k] == v for k, v in CLIENT.items())
        if form["grant_type"] == "authorization_code":
            assert form["code_verifier"] == "fixture-verifier"
            assert form["redirect_uri"] == "https://app.test/api/v1/connections/oauth/callback"
            return httpx.Response(200, json=TOKENS)
        assert form["grant_type"] == "refresh_token"
        assert form["refresh_token"] == TOKENS["refresh_token"]
        return httpx.Response(
            200, json={"access_token": "access-new", "token_type": "bearer", "expires_in": 3600}
        )

    client = gmail(respond)
    authorization_url = urlsplit(client.authorization_url("fixture-state", "fixture-verifier"))
    query = parse_qs(authorization_url.query)
    assert query["code_challenge_method"] == ["S256"]
    assert query["code_challenge"] == [challenge("fixture-verifier")]
    assert query["state"] == ["fixture-state"]
    assert query["scope"] == list(GMAIL.scopes)
    assert query["access_type"] == ["offline"]
    assert CLIENT["client_secret"] not in authorization_url.query
    credential = client.exchange("fixture-code", "fixture-verifier")
    assert TOKENS["refresh_token"] not in repr(credential)
    assert credential.expires_at > now() + timedelta(minutes=59)
    refreshed = client.refresh(credential)
    assert refreshed.refresh_token == credential.refresh_token
    assert client.account(refreshed) == "account@example.org"
    client.revoke(refreshed)


@pytest.mark.parametrize(
    "overrides",
    [
        {"scope": "https://mail.google.com/"},
        {"scope": None},
        {"refresh_token": None},
        {"expires_in": "3600"},
        {"expires_in": 0},
        {"access_token": "a" * 8193},
        {"access_token": "token\r\nInjected: test"},
        {"access_token": ""},
        {"token_type": "Basic"},
    ],
)
def test_token_response_rejects_bad_scope_types_and_bounds(overrides):
    client = gmail(lambda _: httpx.Response(200, json={**TOKENS, **overrides}))
    with pytest.raises(ProviderUnavailable) as error:
        client.exchange("fixture-code", "fixture-verifier")
    assert "access-test-only" not in str(error.value)


@pytest.mark.parametrize(
    ("response", "expected"),
    [
        (httpx.Response(400, json={"error": "invalid_grant"}), GrantRejected),
        (httpx.Response(200, content=b"x" * 32769), ProviderUnavailable),
        (httpx.Response(200, json=[]), ProviderUnavailable),
        (httpx.Response(302, headers={"Location": "https://untrusted.test"}), ProviderUnavailable),
        (httpx.Response(429, content=b"private message"), ProviderUnavailable),
    ],
)
def test_provider_failure_modes(response, expected):
    client = gmail(lambda _: response)
    with pytest.raises(expected):
        client.exchange("fixture-code", "fixture-verifier")


def test_kms_vault_version_operations_and_missing_distinction():
    client = boto3.client(
        "secretsmanager",
        region_name="us-east-1",
        aws_access_key_id="fixture",
        aws_secret_access_key="fixture",
    )
    org, conn, version = uuid4(), uuid4(), uuid4()
    storage = CredentialVault("af-test", KMS, client)
    name = f"af-test/connections/{org}/{conn}/oauth"
    assert storage.reference(org, conn) == "secret://" + name
    credential = gmail(lambda _: httpx.Response(200, json=TOKENS)).exchange("code", "verifier")
    assert json.loads(credential.to_secret_string())["refresh_token"] == TOKENS["refresh_token"]

    with Stubber(client) as stub:
        stub.add_response(
            "create_secret",
            {"VersionId": conn.hex},
            {
                "Name": name,
                "KmsKeyId": KMS,
                "ClientRequestToken": conn.hex,
                "SecretString": credential.to_secret_string(),
            },
        )
        stub.add_response(
            "put_secret_value",
            {"VersionId": version.hex},
            {
                "SecretId": name,
                "ClientRequestToken": version.hex,
                "SecretString": credential.to_secret_string(),
            },
        )
        stub.add_response(
            "get_secret_value",
            {"VersionId": version.hex, "SecretString": credential.to_secret_string()},
            {"SecretId": name, "VersionId": version.hex},
        )
        stub.add_client_error(
            "get_secret_value",
            "ResourceNotFoundException",
            expected_params={"SecretId": name, "VersionId": conn.hex},
        )
        stub.add_client_error(
            "get_secret_value",
            "AccessDeniedException",
            service_message="fixture-sensitive",
            expected_params={"SecretId": name, "VersionId": version.hex},
        )
        stub.add_response("delete_secret", {}, {"SecretId": name, "RecoveryWindowInDays": 7})
        stub.add_client_error(
            "delete_secret",
            "ResourceNotFoundException",
            expected_params={"SecretId": name, "RecoveryWindowInDays": 7},
        )
        stub.add_client_error(
            "delete_secret",
            "InvalidRequestException",
            expected_params={"SecretId": name, "RecoveryWindowInDays": 7},
        )
        stub.add_response("describe_secret", {"DeletedDate": now()}, {"SecretId": name})
        storage.write(org, conn, conn, credential, create=True)
        storage.write(org, conn, version, credential)
        assert storage.read(org, conn, version) == credential
        with pytest.raises(MissingCredential):
            storage.read(org, conn, conn)
        with pytest.raises(VaultUnavailable, match="^$"):
            storage.read(org, conn, version)
        storage.retire(org, conn)
        storage.retire(org, conn)
        storage.retire(org, conn)
        stub.assert_no_pending_responses()


def test_deployment_rejects_missing_vault_and_shared_google_projects(identity):
    settings = identity.settings.model_dump()
    clients = {identity.org: CLIENT}
    with pytest.raises(ValidationError, match="requires OIDC, the vault"):
        Settings.model_validate({**settings, "gmail_oauth_clients": clients})
    with pytest.raises(ValidationError, match="matching customer KMS"):
        Settings.model_validate({**settings, "vault_region": "us-west-2", "vault_kms_key_arn": KMS})
    configured = {
        **settings,
        "vault_region": "us-east-1",
        "vault_kms_key_arn": KMS,
        "integration_account_key": "k" * 48,
    }
    Settings.model_validate({**configured, "gmail_oauth_clients": clients})
    with pytest.raises(ValidationError, match="separate project per tenant"):
        Settings.model_validate(
            {
                **configured,
                "gmail_oauth_clients": {
                    **clients,
                    identity.foreign_org: {
                        **CLIENT,
                        "client_id": "123-other.apps.googleusercontent.com",
                    },
                },
            }
        )
