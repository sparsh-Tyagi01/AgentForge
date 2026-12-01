"""Bounded HTTP and provider signals. Payloads and exceptions stay outside telemetry."""

from collections.abc import Awaitable, Callable, Coroutine
from functools import wraps
from hashlib import sha256
from time import monotonic
from typing import Any, ParamSpec, TypeVar

from opentelemetry.trace import Span, Status, StatusCode, get_current_span

from app.core.observability import runtime
from app.modules.nodes.contracts import NodeFault

P = ParamSpec("P")
T = TypeVar("T")
ACCEPTANCE = {"startWorkflowRun", "replayWorkflowRun", "fireManualTrigger"}
WEBHOOKS = {"acceptSignedWebhook", "acceptGitHubPullRequest"}
HEALTH = {"getLiveness", "getReadiness"}


def http(handle: Span | None, operation: object, status: int, started: float) -> None:
    group = "api"
    if isinstance(operation, str):
        if operation in ACCEPTANCE:
            group = "acceptance"
        elif operation in WEBHOOKS:
            group = "webhook"
        elif operation in HEALTH:
            group = "health"
        elif operation == "streamRunEvents":
            group = "debugger"
    category = "429" if status == 429 else f"{status // 100}xx"
    attrs = {"group": group, "status": category}
    runtime.add("api_requests", attrs=attrs)
    runtime.record("api_duration_seconds", monotonic() - started, attrs)
    if handle is not None:
        handle.set_attribute("agentforge.request_group", group)
        handle.set_attribute("http.response.status_code", status)
        if status >= 500:
            handle.set_status(Status(StatusCode.ERROR))


def failure(exc: Exception) -> str:
    if isinstance(exc, TimeoutError):
        return "timeout"
    if isinstance(exc, NodeFault):
        if exc.error.code == "TIMEOUT":
            return "timeout"
        if exc.error.code == "HTTP_UNAVAILABLE":
            return "unavailable"
    return "failed"


def async_dependency(
    name: str,
) -> Callable[[Callable[P, Awaitable[T]]], Callable[P, Coroutine[Any, Any, T]]]:
    def decorate(function: Callable[P, Awaitable[T]]) -> Callable[P, Coroutine[Any, Any, T]]:
        @wraps(function)
        async def run(*args: P.args, **kwargs: P.kwargs) -> T:
            with runtime.span(name):
                started = monotonic()
                try:
                    result = await function(*args, **kwargs)
                except Exception as exc:
                    runtime.dependency(name, started, failure(exc))
                    raise
                runtime.dependency(name, started, "ok")
                return result

        return run

    return decorate


def sync_dependency(name: str) -> Callable[[Callable[P, T]], Callable[P, T]]:
    def decorate(function: Callable[P, T]) -> Callable[P, T]:
        @wraps(function)
        def run(*args: P.args, **kwargs: P.kwargs) -> T:
            with runtime.span(name):
                started = monotonic()
                try:
                    result = function(*args, **kwargs)
                except Exception as exc:
                    runtime.dependency(name, started, failure(exc))
                    raise
                runtime.dependency(name, started, "ok")
                return result

        return run

    return decorate


def model_usage(deployment: str, *, input_tokens: int, output_tokens: int, embedding: bool) -> None:
    if runtime.configured() is None:
        return
    name = "model.embedding" if embedding else "model.inference"
    handle = get_current_span()
    # Deployment labels are keyed to a registry revision and never export the operator's alias.
    handle.set_attribute("gen_ai.request.model", sha256(deployment.encode()).hexdigest()[:16])
    handle.set_attribute("langfuse.observation.type", "embedding" if embedding else "generation")
    handle.set_attribute("gen_ai.usage.input_tokens", input_tokens)
    handle.set_attribute("gen_ai.usage.output_tokens", output_tokens)
    runtime.add("provider_tokens", input_tokens, {"operation": name, "kind": "input"})
    runtime.add("provider_tokens", output_tokens, {"operation": name, "kind": "output"})


def provider_status(operation: str, status: int) -> None:
    get_current_span().set_attribute("http.response.status_code", status)
    category = "429" if status == 429 else f"{status // 100}xx"
    runtime.add("provider_responses", attrs={"operation": operation, "status": category})
