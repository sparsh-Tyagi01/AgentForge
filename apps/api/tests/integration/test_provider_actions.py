import base64
import json
import subprocess
from datetime import UTC, datetime, timedelta
from hashlib import sha256
from hmac import digest
from uuid import uuid4

import httpx
import pytest
from app.modules.integrations.actions.client import ProviderClient
from app.modules.integrations.actions.contracts import SPECS, ActionCredential
from app.modules.tools import provider_executor
from app.modules.workflows.registry import PROVIDER_NODE_TYPES
from test_durable_runs import accept, drain, execute, nodes, published, tick, url
from test_node_sdk import Bytes
from test_tool_gateway import approvals, resolve
from test_workflow_compiler import edge, entry, node

pytestmark = pytest.mark.integration
KMS = "arn:aws:kms:us-east-1:123456789012:key/8f57c3b0-7eac-44b9-995e-74d148b05ab1"
TOKEN = "123456789:" + "a" * 35
RESOURCE = {
    "github": "example/project",
    "gmail": "workflow@example.net",
    "telegram": "-100123456789",
    "slack": "C0123456789",
    "sheets": "abcdefghijk12345/Sheet1!A1:B50",
}
INPUTS = {
    "github.pull_requests.read": {"repository": RESOURCE["github"], "number": 29},
    "github.pull_requests.comment": {
        "repository": RESOURCE["github"],
        "number": 29,
        "body": "Review completed.",
    },
    "gmail.read_message": {"id": "mail1"},
    "gmail.create_draft": {"to": "team@example.net", "subject": "Update", "body": "Draft text"},
    "telegram.send_message": {"text": "Telegram update"},
    "slack.post_message": {"text": "Slack update"},
    "sheets.read_values": {},
    "sheets.append_values": {"rows": [["=test", 2]]},
}


def setup(h):
    h.settings = h.settings.model_copy(
        update={"vault_region": "us-east-1", "vault_kms_key_arn": KMS}
    )
    h.app.state.identity_settings = h.settings


def bind(h, tool):
    spec = SPECS[tool]
    payload = {
        "id": str(uuid4()),
        "provider": spec.provider,
        "scopes": [spec.scope],
        "resource": RESOURCE[spec.provider],
    }
    if tool == "gmail.create_draft":
        payload["recipient_domain"] = "example.net"
    response = h.client.post(
        f"/api/v1/organizations/{h.org}/provider-connections", json=payload, headers=h.headers
    )
    assert response.status_code == 201, response.text
    assert "credential_ref" not in response.text and TOKEN not in response.text
    return payload


def policy(h, host, decision="ALLOW", version=0):
    response = h.client.post(
        f"/api/v1/organizations/{h.org}/tool-policy",
        json={"current_version": version, "policy": {"hosts": {host: decision}}},
        headers=h.headers,
    )
    assert response.status_code == 201, response.text


def response(value, **headers):
    return httpx.Response(
        200,
        headers={"content-type": "application/json", **headers},
        stream=Bytes(json.dumps(value).encode()),
    )


def mock_provider(monkeypatch, h, binding, handler, **changes):
    requests = []
    vault_calls = []
    credential = {key: value for key, value in binding.items() if key != "id"}
    credential.update(
        {
            "access_token": TOKEN,
            "expires_at": datetime.now(UTC) + timedelta(minutes=15),
            **changes,
        }
    )

    class FixtureVault:
        def read_action(self, tenant, conn):
            assert tenant == h.org and str(conn) == binding["id"]
            vault_calls.append(conn)
            return ActionCredential.model_validate(credential)

    def outbound(request):
        requests.append(request)
        return handler(request)

    monkeypatch.setattr(provider_executor, "aws_vault", lambda *_: FixtureVault())
    monkeypatch.setattr(
        provider_executor, "ProviderClient", lambda: ProviderClient(httpx.MockTransport(outbound))
    )
    return requests, vault_calls


def run_action(h, tool, binding, event):
    node_type, version = PROVIDER_NODE_TYPES[tool]
    graph = entry()
    graph["nodes"].append(
        dict(node("action", node_type, connection_id=binding["id"]), version=version)
    )
    graph["edges"].append(edge("trigger", "event", "action"))
    workflow, _ = published(h, graph)
    run = accept(h, workflow, {"event": event})
    (delivery,) = drain(h)
    execute(h, delivery)
    tick(h, run)
    (action,) = drain(h)
    execute(h, action)
    tick(h, run)
    return run


def confirm(h, run):
    (row,) = approvals(h, run)
    assert row["status"] == "REQUESTED"
    assert resolve(h, run, row).status_code == 403
    h.role("approver")
    assert resolve(h, run, row, digest="0" * 64).status_code == 409
    authorized = resolve(h, run, row)
    assert authorized.status_code == 200, authorized.text
    h.authenticate(h.owner)
    tick(h, run)
    (resumed,) = drain(h)
    execute(h, resumed)
    execute(h, resumed)
    tick(h, run)
    assert approvals(h, run)[0]["status"] == "CONSUMED"


@pytest.mark.parametrize("tool", list(SPECS))
def test_example_workflows_use_typed_provider_contracts(pg_identity, monkeypatch, tool):
    h = pg_identity
    setup(h)
    spec = SPECS[tool]
    binding = bind(h, tool)
    if spec.write:
        # ALLOW still requires an independent approval for every provider write.
        policy(h, spec.host)

    def provider(request):
        assert request.url.scheme == "https" and request.url.host == spec.host
        if tool != "github.pull_requests.comment":
            assert request.method == ("POST" if spec.write else "GET")
        body = json.loads(request.content) if request.content else {}
        if spec.provider != "telegram":
            assert request.headers["Authorization"] == f"Bearer {TOKEN}"
        if tool == "github.pull_requests.read":
            assert request.url.path == "/repos/example/project/pulls/29/files"
            page = request.url.params["page"]
            return response(
                [{"filename": f"{page}.py", "status": "modified", "patch": "+test"}],
                **({"link": '<https://malicious.invalid/>; rel="next"'} if page == "1" else {}),
            )
        if tool == "github.pull_requests.comment":
            if request.method == "GET":
                assert request.url.path == "/repos/example/project/pulls/29"
                return response({"number": 29})
            assert request.method == "POST"
            assert request.url.path == "/repos/example/project/issues/29/comments"
            assert body == {"body": "Review completed."}
            return response({"id": 123})
        if tool == "gmail.read_message":
            assert (
                request.url.path.endswith("/messages/mail1")
                and request.url.params["format"] == "raw"
            )
            raw = base64.urlsafe_b64encode(b"Subject: Sample\r\n\r\nHere is the email").decode()
            return response({"id": "mail1", "threadId": "thread1", "raw": raw})
        if tool == "gmail.create_draft":
            assert request.url.path.endswith("/drafts")
            value = base64.urlsafe_b64decode(body["message"]["raw"])
            assert b"To: team@example.net" in value and b"Draft text" in value
            return response({"id": "draft1"})
        if tool == "telegram.send_message":
            assert request.url.path == f"/bot{TOKEN}/sendMessage"
            assert body["chat_id"] == int(RESOURCE["telegram"]) and "parse_mode" not in body
            return response(
                {"ok": True, "result": {"message_id": 123, "chat": {"id": body["chat_id"]}}}
            )
        if tool == "slack.post_message":
            assert (
                request.url.path == "/api/chat.postMessage" and body["channel"] == RESOURCE["slack"]
            )
            assert body["mrkdwn"] is False
            return response({"ok": True, "ts": "123.456", "channel": body["channel"]})
        if tool == "sheets.read_values":
            assert request.url.path.endswith("/values/Sheet1!A1:B50")
            return response({"values": [["data", 2]]})
        assert request.url.path.endswith("/values/Sheet1!A1:B50:append")
        assert request.url.params["valueInputOption"] == "RAW"
        assert body == {"values": [["=test", 2]]}
        return response({"updates": {"updatedRows": 1}})

    requests, vault_calls = mock_provider(monkeypatch, h, binding, provider)
    run = run_action(h, tool, binding, INPUTS[tool])
    if spec.write:
        assert not requests and not vault_calls
        assert nodes(h, run)["action"]["status"] == "WAITING_APPROVAL"
        assert approvals(h, run)[0]["arguments"] == INPUTS[tool]
        confirm(h, run)
    assert len(requests) == (2 if spec.provider == "github" else 1)
    assert len(vault_calls) == 1
    output = nodes(h, run)["action"]["outputs"]
    assert "output" in output and TOKEN not in json.dumps(output)
    assert h.client.get(url(h, run)).json()["status"] == "COMPLETED"


@pytest.mark.parametrize(
    "case", ["no_policy", "denied_policy", "wrong_repo", "expired", "wrong_secret"]
)
def test_provider_grants_and_credentials_fail_closed(pg_identity, monkeypatch, case):
    h = pg_identity
    setup(h)
    tool = (
        "slack.post_message"
        if case in {"no_policy", "denied_policy"}
        else "github.pull_requests.read"
    )
    if case == "denied_policy":
        policy(h, SPECS[tool].host, "DENY")
    binding = bind(h, tool)
    changes = {}
    if case == "expired":
        changes["expires_at"] = datetime.now(UTC) - timedelta(minutes=1)
    if case == "wrong_secret":
        changes["resource"] = "different/repository"
    requests, vault_calls = mock_provider(
        monkeypatch, h, binding, lambda request: pytest.fail("provider was called"), **changes
    )
    event = INPUTS[tool] if case != "wrong_repo" else {"repository": "different/repo", "number": 29}
    run = run_action(h, tool, binding, event)
    assert h.client.get(url(h, run)).json()["status"] == "FAILED"
    assert not requests
    assert len(vault_calls) == (1 if changes else 0)
    assert not approvals(h, run)


def test_github_webhook_hmac_durable_replay_and_repository_scope(pg_identity, monkeypatch):
    h = pg_identity
    setup(h)
    secret = "s" * 48
    from pydantic import SecretStr

    h.settings = h.settings.model_copy(update={"webhook_keys": {h.org: {"pr": SecretStr(secret)}}})
    h.app.state.identity_settings = h.settings
    binding = bind(h, "github.pull_requests.read")
    version_graph = entry()
    version_graph["nodes"] = [
        dict(node("trigger", "github.pr_trigger", connection_id=binding["id"]), version="2"),
        dict(node("action", "github.read_pr", connection_id=binding["id"]), version="2"),
    ]
    version_graph["edges"].append(edge("trigger", "event", "action"))
    workflow, version = published(h, version_graph)
    created = h.client.post(
        workflow + "/triggers",
        headers=h.headers,
        json={"type": "webhook", "version_id": version, "key_id": "pr", "enabled": True},
    )
    assert created.status_code == 201, created.text
    hook = f"/api/v1/hooks/github/{h.org}/{created.json()['id']}"

    def deliver(repository, *, valid=True, kind="pull_request"):
        body = json.dumps(
            {
                "repository": {"full_name": repository},
                "number": 29,
                "action": "opened",
                "pull_request": {"number": 29},
            }
        ).encode()
        signature = digest(secret.encode(), body, sha256).hex() if valid else "0" * 64
        return h.client.post(
            hook,
            content=body,
            headers={
                "Content-Type": "application/json",
                "X-Hub-Signature-256": "sha256=" + signature,
                "X-GitHub-Event": kind,
                "X-GitHub-Delivery": str(uuid4()),
            },
        )

    requests, _ = mock_provider(monkeypatch, h, binding, lambda request: response([]))
    assert deliver("Example/Project", valid=False).status_code == 401
    assert deliver("Foreign/Project").status_code == 403
    assert deliver("Example/Project", kind="ping").status_code == 204
    assert not drain(h)
    accepted = deliver("Example/Project")
    assert accepted.status_code == 202, accepted.text
    assert accepted.json() == deliver("Example/Project").json()
    run = {"id": accepted.json()["run_id"]}
    (starter,) = drain(h)
    execute(h, starter)
    tick(h, run)
    (action,) = drain(h)
    execute(h, action)
    tick(h, run)
    assert len(requests) == 1
    assert h.client.get(url(h, run)).json()["status"] == "COMPLETED"


def test_registration_permissions_and_unsafe_downgrade(pg_identity, migration_database):
    h = pg_identity
    setup(h)
    binding = bind(h, "slack.post_message")
    path = f"/api/v1/organizations/{h.org}/provider-connections"
    assert (
        h.client.post(
            path,
            headers=h.headers,
            json={
                **binding,
                "id": str(uuid4()),
                "access_token": "never-accept-this",
            },
        ).status_code
        == 422
    )
    assert (
        h.client.post(path + f"/{binding['id']}/revoke", headers=h.headers).json()["status"]
        == "REVOKED"
    )
    h.role("editor")
    assert h.client.get(path).status_code == 403
    h.authenticate(h.other)
    assert h.client.get(path).status_code == 404
    _, env, root = migration_database
    result = subprocess.run(
        ["alembic", "-c", "apps/api/alembic.ini", "downgrade", "0010_tool_gateway"],
        cwd=root,
        env=env,
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert result.returncode != 0
    assert "provider action connections prevent downgrade" in result.stderr


def test_connection_revoked_after_approval_blocks_vault_and_provider(pg_identity, monkeypatch):
    h = pg_identity
    setup(h)
    tool = "slack.post_message"
    binding = bind(h, tool)
    policy(h, SPECS[tool].host)
    requests, vault = mock_provider(
        monkeypatch, h, binding, lambda request: pytest.fail("provider was called")
    )
    run = run_action(h, tool, binding, INPUTS[tool])
    (pending,) = approvals(h, run)
    h.role("approver")
    assert resolve(h, run, pending).status_code == 200
    h.authenticate(h.owner)
    tick(h, run)
    (delivery,) = drain(h)
    path = f"/api/v1/organizations/{h.org}/provider-connections/{binding['id']}/revoke"
    assert h.client.post(path, headers=h.headers).status_code == 200
    execute(h, delivery)
    tick(h, run)
    assert not requests and not vault
    assert nodes(h, run)["action"]["outputs"]["error"]["reason_code"] == "TOOL_RESOURCE_DENIED"
