import asyncio
import json
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import boto3
import httpx
import pytest
from app.modules.integrations.actions.client import ProviderClient
from app.modules.integrations.actions.contracts import ActionCredential, Pull
from app.modules.integrations.vault import CredentialVault, VaultUnavailable
from app.modules.nodes.contracts import NodeFault
from botocore.stub import Stubber
from pydantic import ValidationError
from test_node_sdk import Bytes

GITHUB = {
    "provider": "github",
    "resource": "team/repo",
    "scopes": ["pull_requests:read"],
    "access_token": "fixture-token",
    "expires_at": datetime.now(UTC) + timedelta(minutes=30),
}


@pytest.mark.parametrize(
    "status,headers,body,error,retryable",
    [
        (302, {"location": "https://foreign.invalid"}, b"{}", "HTTP_REJECTED", False),
        (403, {"x-ratelimit-remaining": "0"}, b"{}", "HTTP_UNAVAILABLE", True),
        (429, {"retry-after": "19"}, b"{}", "HTTP_UNAVAILABLE", True),
        (200, {}, b'{"duplicate":1,"duplicate":2}', "HTTP_INVALID_RESPONSE", False),
        (200, {"content-encoding": "gzip"}, b"{}", "HTTP_INVALID_RESPONSE", False),
    ],
)
def test_read_transport_failures_and_retry_hints(status, headers, body, error, retryable):
    def provider(request):
        assert request.url.host == "api.github.com"
        return httpx.Response(
            status, headers={"content-type": "application/json", **headers}, stream=Bytes(body)
        )

    with pytest.raises(NodeFault, match=error) as caught:
        asyncio.run(
            ProviderClient(httpx.MockTransport(provider)).execute(
                "github.pull_requests.read",
                Pull(repository="team/repo", number=3),
                ActionCredential.model_validate(GITHUB),
            )
        )
    assert caught.value.error.retryable == retryable
    assert caught.value.retry_after_seconds == (19 if status == 429 else 0)


def test_diff_pagination_has_a_hard_ceiling():
    calls = []

    def provider(request):
        calls.append(request.url.params["page"])
        return httpx.Response(
            200,
            headers={
                "content-type": "application/json",
                "link": '<https://foreign.invalid/path>; rel="next"',
            },
            stream=Bytes(b'[{"filename":"main.py","status":"modified","patch":"+line"}]'),
        )

    result = asyncio.run(
        ProviderClient(httpx.MockTransport(provider)).execute(
            "github.pull_requests.read",
            Pull(repository="team/repo", number=3),
            ActionCredential.model_validate(GITHUB),
        )
    )
    assert calls == ["1", "2", "3"] and result["truncated"] is True


def test_vault_namespace_and_current_stage_are_bound_in_the_aws_request():
    org, conn = uuid4(), uuid4()
    client = boto3.client(
        "secretsmanager",
        region_name="us-east-1",
        aws_access_key_id="fixture",
        aws_secret_access_key="fixture",
    )
    vault = CredentialVault("af-local", "fixture-key", client)
    params = {
        "SecretId": f"af-local/connections/{org}/{conn}/tool-credential",
        "VersionStage": "AWSCURRENT",
    }
    with Stubber(client) as stub:
        stub.add_response(
            "get_secret_value", {"SecretString": json.dumps(GITHUB, default=str)}, params
        )
        stub.add_client_error(
            "get_secret_value",
            "AccessDeniedException",
            service_message="private-provider-detail",
            expected_params=params,
        )
        assert "fixture-token" not in repr(vault.read_action(org, conn))
        with pytest.raises(VaultUnavailable, match="^$"):
            vault.read_action(org, conn)


def test_telegram_credential_cannot_change_path_or_add_query():
    with pytest.raises(ValidationError):
        ActionCredential.model_validate(
            {
                "provider": "telegram",
                "resource": "-100123456789",
                "scopes": ["bot:send"],
                "access_token": "12345:secret/path?param=x",
                "expires_at": GITHUB["expires_at"],
            }
        )
