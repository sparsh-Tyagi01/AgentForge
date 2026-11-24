import asyncio
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import httpx
import pytest
from app.core.config import Settings
from app.modules.nodes import runtime
from app.modules.nodes.contracts import Completed, Failed, NodeContext, Waiting
from app.modules.workflows.registry import REGISTRY
from app.security.egress import HTTP_READ, PolicyHttpAction

NOW = datetime(2026, 11, 24, tzinfo=UTC)
TENANT = uuid4()
URL = "https://reports.example.net/metrics"


@pytest.fixture
def settings():
    return Settings(
        database_url="postgresql+psycopg://test:p@localhost/test",
        redis_url="redis://localhost/0",
        http_egress_hosts={
            TENANT: ("reports.example.net",),
        },
    )


def context(inputs, **changes):
    return NodeContext.model_validate(
        dict(
            run_id=uuid4(),
            organization_id=TENANT,
            node_id="node",
            attempt_id=uuid4(),
            deadline=NOW + timedelta(minutes=1),
            inputs=inputs,
        )
        | changes
    )


@pytest.mark.parametrize(
    "type_,config,inputs,port,expected",
    [
        ("manual.trigger", {}, {"event": {"x": 1}}, "event", {"x": 1}),
        ("data.constant", {"value": False}, {"input": None}, "output", False),
        ("data.transform", {"operation": "trim"}, {"input": " x "}, "output", "x"),
        (
            "data.transform",
            {"operation": "keys"},
            {"input": {"z": 1, "a": 2}},
            "output",
            ["a", "z"],
        ),
        ("data.transform", {"operation": "length"}, {"input": [1, 2]}, "output", 2),
        ("data.boolean_field", {"field": "v"}, {"input": {"v": False}}, "output", False),
        ("data.text_field", {"field": "v"}, {"input": {"v": "x"}}, "output", "x"),
        ("data.json_parse", {}, {"input": '{"x":1}'}, "output", {"x": 1}),
        ("logic.condition", {}, {"predicate": False, "input": 1}, "false", 1),
        ("logic.condition", {}, {"predicate": True, "input": 1}, "true", 1),
        ("logic.switch", {"cases": ["a", "b"]}, {"selector": "b", "input": 1}, "case1", 1),
        ("logic.switch", {"cases": ["a"]}, {"selector": "other", "input": 1}, "default", 1),
        ("logic.merge", {"mode": "all_active"}, {"items": [None, 1]}, "output", [None, 1]),
        ("logic.merge", {"mode": "any_success"}, {"items": [0, 1]}, "output", [0]),
        (
            "control.error",
            {},
            {"input": {"code": "NODE_FAILED"}},
            "output",
            {"code": "NODE_FAILED", "retryable": False, "reason_code": None},
        ),
    ],
)
def test_builtin_contracts(settings, type_, config, inputs, port, expected):
    sdk = runtime.NodeRuntime(settings, clock=lambda: NOW)
    result = asyncio.run(sdk.execute(type_, "1", config, context(inputs)))
    assert isinstance(result, Completed)
    assert result.outputs == {port: expected}
    assert type(result.outputs[port]) is type(expected)
    assert result.outcome == (port if port in {"true", "false", "case1", "default"} else "success")


@pytest.mark.parametrize(
    "type_,config,inputs,code",
    [
        ("manual.trigger", {"extra": 1}, {"event": {}}, "INVALID_CONFIG"),
        ("data.constant", {}, {"input": 1}, "INVALID_CONFIG"),
        ("data.transform", {"operation": "__import__"}, {"input": 1}, "INVALID_CONFIG"),
        ("data.transform", {"operation": "keys"}, {"input": True}, "INVALID_VALUE"),
        ("logic.condition", {}, {"input": 1, "predicate": 1}, "INVALID_INPUT"),
        (
            "logic.switch",
            {"cases": ["same", "same"]},
            {"input": 1, "selector": "same"},
            "INVALID_CONFIG",
        ),
        ("logic.merge", {"mode": "any_success"}, {"items": []}, "INVALID_INPUT"),
        ("logic.merge", {"mode": "all_active"}, {"items": [1] * 33}, "INVALID_INPUT"),
        ("logic.delay", {"seconds": True}, {"input": 1}, "INVALID_CONFIG"),
        ("data.json_parse", {}, {"input": '{"a":1,"a":2}'}, "INVALID_VALUE"),
        ("data.boolean_field", {"field": "a"}, {"input": {"a": 1}}, "INVALID_VALUE"),
        ("data.text_field", {"field": "a"}, {"input": {}}, "INVALID_VALUE"),
        ("control.error", {}, {"input": {"code": "UNKNOWN", "raw": "secret"}}, "INVALID_INPUT"),
        (
            "http.request",
            {"url": "https://user:password@reports.example.net"},
            {"input": None},
            "INVALID_CONFIG",
        ),
        ("manual.trigger", {}, {"event": {"password": "top-secret"}}, "INVALID_INPUT"),
        (
            "data.constant",
            {"value": {"access_token": "top-secret"}},
            {"input": None},
            "INVALID_CONFIG",
        ),
        ("data.json_parse", {}, {"input": '{"password":"top-secret"}'}, "INVALID_OUTPUT"),
    ],
)
def test_rejects_invalid_and_sensitive_data(settings, type_, config, inputs, code):
    sdk = runtime.NodeRuntime(settings, clock=lambda: NOW)
    result = asyncio.run(
        sdk.execute(type_, "1", config, context(inputs, capability_grants=frozenset({HTTP_READ})))
    )
    assert isinstance(result, Failed)
    assert result.error.code == code
    assert "top-secret" not in result.model_dump_json()


def test_delay_wait_resume_and_deadline(settings):
    current = NOW
    sdk = runtime.NodeRuntime(settings, clock=lambda: current)
    ctx = context({"input": "value"})
    result = asyncio.run(sdk.execute("logic.delay", "1", {"seconds": 3}, ctx))
    assert isinstance(result, Waiting)
    assert result.resume_at == NOW + timedelta(seconds=3)
    resume = ctx.model_copy(update={"resume_at": result.resume_at})
    assert asyncio.run(sdk.execute("logic.delay", "1", {"seconds": 3}, resume)) == result
    current = result.resume_at
    result = asyncio.run(sdk.execute("logic.delay", "1", {"seconds": 3}, resume))
    assert isinstance(result, Completed) and result.outputs == {"output": "value"}
    current = ctx.deadline
    assert asyncio.run(sdk.execute("logic.delay", "1", {"seconds": 3}, ctx)).error.code == (
        "DEADLINE_EXCEEDED"
    )


def test_exact_registry_and_failure_contract(settings):
    sdk = runtime.NodeRuntime(settings, clock=lambda: NOW)
    assert set(sdk.registry) == {key for key, item in REGISTRY.items() if item.executable}
    ctx = context({"input": None})
    assert asyncio.run(sdk.execute("control.fail", "999", {}, ctx)).error.code == "UNKNOWN_NODE"
    result = asyncio.run(sdk.execute("control.fail", "1", {"code": "EXPECTED"}, ctx))
    assert result.error.code == "NODE_FAILED" and result.error.reason_code == "EXPECTED"
    assert result.retry_at is None


class Bytes(httpx.AsyncByteStream):
    def __init__(self, body):
        self.body = body

    async def __aiter__(self):
        yield self.body


def mock_action(settings, monkeypatch, send, addresses=("93.184.216.34",)):
    queries = []

    async def lookup(host):
        queries.append(host)
        return addresses

    action = PolicyHttpAction(
        settings.http_egress_hosts, resolver=lookup, transport=httpx.MockTransport(send)
    )
    monkeypatch.setattr(runtime, "PolicyHttpAction", lambda rules: action)
    return runtime.NodeRuntime(settings, clock=lambda: NOW), queries


def http(sdk, **changes):
    ctx = context(
        {"input": {"internal": "must not send"}},
        **({"capability_grants": frozenset({HTTP_READ})} | changes),
    )
    return asyncio.run(sdk.execute("http.request", "1", {"url": URL}, ctx))


def test_http_uses_pinned_address_and_returns_only_typed_json(settings, monkeypatch):
    def send(request):
        assert request.method == "GET"
        assert request.url == httpx.URL("https://93.184.216.34/metrics")
        assert request.headers["host"] == "reports.example.net"
        assert request.extensions["sni_hostname"] == "reports.example.net"
        assert "authorization" not in request.headers and request.content == b""
        return httpx.Response(
            200,
            headers={
                "content-type": "application/json",
                "set-cookie": "sensitive=value",
            },
            stream=Bytes(b'{"count":3}'),
        )

    sdk, queries = mock_action(settings, monkeypatch, send)
    result = http(sdk)
    assert isinstance(result, Completed) and result.outputs == {"output": {"count": 3}}
    assert queries == ["reports.example.net"]


@pytest.mark.parametrize(
    "addresses",
    [
        ("127.0.0.1",),
        ("169.254.169.254",),
        ("10.1.2.3", "93.184.216.34"),
        ("::ffff:127.0.0.1",),
        ("224.0.0.1",),
        (),
    ],
)
def test_http_blocks_nonpublic_or_missing_dns(settings, monkeypatch, addresses):
    def send(request):
        pytest.fail("Unsafe destination received a request")

    sdk, queries = mock_action(settings, monkeypatch, send, addresses)
    assert http(sdk).error.code == "EGRESS_DENIED"
    assert len(queries) == 1


def test_http_requires_grant_policy_and_attempt_budget_before_network(settings, monkeypatch):
    def send(request):
        pytest.fail("Unauthorized request reached transport")

    sdk, queries = mock_action(settings, monkeypatch, send)
    assert http(sdk, capability_grants=frozenset()).error.code == "UNAUTHORIZED"
    assert http(sdk, organization_id=uuid4()).error.code == "EGRESS_DENIED"
    assert http(sdk, attempt_number=3).error.code == "ATTEMPT_LIMIT"
    assert not queries


@pytest.mark.parametrize(
    "status,body,headers,code",
    [
        (302, b"{}", {"location": "https://internal.example.net"}, "HTTP_REJECTED"),
        (404, b'{"secret":"raw"}', {}, "HTTP_REJECTED"),
        (200, b"not JSON", {}, "HTTP_INVALID_RESPONSE"),
        (200, b"x" * 65537, {}, "HTTP_INVALID_RESPONSE"),
        (200, b"{}", {"content-encoding": "gzip"}, "HTTP_INVALID_RESPONSE"),
        (200, b'{"refresh_token":"secret"}', {}, "INVALID_OUTPUT"),
    ],
)
def test_http_rejects_unsafe_responses(settings, monkeypatch, status, body, headers, code):
    calls = []

    def send(request):
        calls.append(request)
        return httpx.Response(
            status, headers={"content-type": "application/json"} | headers, stream=Bytes(body)
        )

    sdk, _ = mock_action(settings, monkeypatch, send)
    result = http(sdk)
    assert result.error.code == code and result.retry_at is None
    assert "secret" not in result.model_dump_json()
    assert len(calls) == 1


def test_http_retries_are_bounded_and_reported_without_sleep(settings, monkeypatch):
    def send(request):
        return httpx.Response(503, stream=Bytes(b"private provider diagnostics"))

    sdk, queries = mock_action(settings, monkeypatch, send)
    first = http(sdk)
    assert first.error.code == "HTTP_UNAVAILABLE" and first.error.retryable
    assert first.retry_at == NOW + timedelta(seconds=2)
    assert len(queries) == 1
    assert http(sdk, attempt_number=2).retry_at is None
    assert http(sdk, deadline=NOW + timedelta(seconds=1)).retry_at is None


def test_http_times_out_and_cancels_transport(settings, monkeypatch):
    cancelled = []

    async def send(request):
        try:
            await asyncio.sleep(60)
        finally:
            cancelled.append(True)

    sdk, _ = mock_action(settings, monkeypatch, send)
    result = http(sdk, deadline=NOW + timedelta(milliseconds=20))
    assert result.error.code == "TIMEOUT"
    assert result.retry_at is None and cancelled == [True]


def test_unexpected_and_wrong_typed_executor_failures_do_not_leak(settings, caplog):
    from dataclasses import replace

    class Broken:
        async def execute(self, config, ctx, now):
            raise RuntimeError("sensitive exception")

    class WrongOutput:
        async def execute(self, config, ctx, now):
            return Completed(outputs={"event": "not an object"})

    sdk = runtime.NodeRuntime(settings, clock=lambda: NOW)
    original = sdk.registry["manual.trigger", "1"]
    for executor, code in [(Broken(), "INTERNAL_ERROR"), (WrongOutput(), "INVALID_OUTPUT")]:
        sdk.registry = {("manual.trigger", "1"): replace(original, executor=executor)}
        result = asyncio.run(sdk.execute("manual.trigger", "1", {}, context({"event": {}})))
        assert result.error.code == code
        assert "sensitive exception" not in result.model_dump_json()
    assert "sensitive exception" not in caplog.text


@pytest.mark.parametrize(
    "url",
    [
        "http://reports.example.net",
        "https://127.0.0.1",
        "https://reports.example.net@other.net/",
        "https://reports.example.net:444",
        "https://reports.example.net/?token=raw",
        "https://reports.example.net/#fragment",
        "https://reports.example.net./",
    ],
)
def test_http_rejects_invalid_destinations(settings, url):
    sdk = runtime.NodeRuntime(settings, clock=lambda: NOW)
    ctx = context({"input": None}, capability_grants=frozenset({HTTP_READ}))
    result = asyncio.run(sdk.execute("http.request", "1", {"url": url}, ctx))
    assert result.error.code == "INVALID_CONFIG"
    assert url not in result.model_dump_json()


def test_external_cancellation_propagates(settings, monkeypatch):
    async def scenario():
        started = asyncio.Event()

        async def send(request):
            started.set()
            await asyncio.sleep(60)

        sdk, _ = mock_action(settings, monkeypatch, send)
        task = asyncio.create_task(
            sdk.execute(
                "http.request",
                "1",
                {"url": URL},
                context({"input": None}, capability_grants=frozenset({HTTP_READ})),
            )
        )
        await started.wait()
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    asyncio.run(scenario())


@pytest.mark.parametrize("foreign", [False, True])
def test_result_artifact_reference_must_belong_to_context_tenant(settings, foreign):
    from dataclasses import replace

    owner = uuid4() if foreign else TENANT
    ref = f"artifact://{owner}/{uuid4()}"

    class Artifact:
        async def execute(self, config, ctx, now):
            return Completed(outputs={"event": {}}, artifact_refs=(ref,))

    sdk = runtime.NodeRuntime(settings, clock=lambda: NOW)
    key = ("manual.trigger", "1")
    sdk.registry = {key: replace(sdk.registry[key], executor=Artifact())}
    result = asyncio.run(sdk.execute(*key, {}, context({"event": {}})))
    if foreign:
        assert result.error.code == "INVALID_OUTPUT" and ref not in result.model_dump_json()
    else:
        assert result.artifact_refs == (ref,)
