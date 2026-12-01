"""LiteLLM Proxy adapter with a single TLS request and no transparent retries."""

from datetime import UTC, datetime
from typing import Annotated, Literal, Protocol

import httpx
from pydantic import BaseModel, ConfigDict, Field, SecretStr, ValidationError, model_validator

from app.core.observability.instrumentation import async_dependency, model_usage, provider_status
from app.modules.inference.contracts import Model
from app.modules.inference.prompts import Prompt
from app.modules.nodes.contracts import NodeFault
from app.security.egress import decode_json, retry_after_seconds

MAX_RESPONSE_BYTES = 48 * 1024
Tokens = Annotated[int, Field(ge=0, le=10_000_000)]


class ProxyModel(BaseModel):
    model_config = ConfigDict(strict=True, extra="ignore", hide_input_in_errors=True)


class InputDetails(ProxyModel):
    cached_tokens: Tokens = 0


class Meter(ProxyModel):
    prompt_tokens: Tokens
    completion_tokens: Tokens
    total_tokens: Tokens
    prompt_tokens_details: InputDetails | None = None

    @property
    def cached(self) -> int:
        return self.prompt_tokens_details.cached_tokens if self.prompt_tokens_details else 0

    @model_validator(mode="after")
    def consistent(self) -> "Meter":
        if self.total_tokens != self.prompt_tokens + self.completion_tokens or (
            self.cached > self.prompt_tokens
        ):
            raise ValueError("Invalid provider usage counters")
        return self


class Message(ProxyModel):
    role: Literal["assistant"]
    content: str | None = Field(default=None, max_length=28000)
    refusal: str | None = Field(default=None, max_length=28000)
    tool_calls: list[object] | None = None
    function_call: object | None = None


class Choice(ProxyModel):
    index: Literal[0]
    finish_reason: Annotated[str, Field(max_length=64)]
    message: Message


class Completion(ProxyModel):
    model: Annotated[str, Field(min_length=1, max_length=128)]
    usage: Meter
    # Keep usage even when the choices envelope is missing or malformed.
    choices: object = None


class InferenceProvider(Protocol):
    async def complete(
        self,
        model: Model,
        prompt: Prompt,
        key: SecretStr,
    ) -> Completion: ...


class LiteLLMProxy:
    def __init__(self, origin: str, transport: httpx.AsyncBaseTransport | None = None) -> None:
        self.origin = origin
        self.transport = transport

    @async_dependency("model.inference")
    async def complete(self, model: Model, prompt: Prompt, key: SecretStr) -> Completion:
        request = httpx.Request(
            "POST",
            self.origin + "/v1/chat/completions",
            headers={
                "Authorization": "Bearer " + key.get_secret_value(),
                "Accept": "application/json",
                "Accept-Encoding": "identity",
                "x-litellm-num-retries": "0",
            },
            json={
                "model": model.proxy_alias,
                "messages": [
                    {"role": "system", "content": prompt.system},
                    {"role": "user", "content": prompt.source},
                ],
                "stream": False,
                "n": 1,
                "max_tokens": model.max_output_tokens,
                "num_retries": 0,
                "disable_fallbacks": True,
                "response_format": {
                    "type": "json_schema",
                    "json_schema": {
                        "name": "agentforge_inference",
                        "strict": True,
                        "schema": prompt.schema,
                    },
                },
            },
            extensions={"timeout": dict.fromkeys(("connect", "read", "write", "pool"), 5.0)},
        )
        transport = self.transport or httpx.AsyncHTTPTransport(trust_env=False, retries=0)
        try:
            async with transport:
                response = await transport.handle_async_request(request)
                provider_status("model.inference", response.status_code)
                try:
                    if response.status_code in {408, 429} or response.status_code >= 500:
                        raise NodeFault(
                            "HTTP_UNAVAILABLE",
                            retryable=True,
                            reason_code="LLM_UNAVAILABLE",
                            retry_after_seconds=retry_after_seconds(
                                response.headers.get("retry-after", ""),
                                datetime.now(UTC),
                            ),
                        )
                    if response.status_code != 200:
                        raise NodeFault("HTTP_REJECTED", reason_code="LLM_REJECTED")
                    if (
                        response.headers.get("content-encoding", "identity").lower() != "identity"
                        or response.headers.get("content-type", "").split(";", 1)[0].strip().lower()
                        != "application/json"
                    ):
                        raise ValueError
                    content = bytearray()
                    async for chunk in response.aiter_raw():
                        if len(content) + len(chunk) > MAX_RESPONSE_BYTES:
                            raise ValueError
                        content.extend(chunk)
                    completed = Completion.model_validate(decode_json(content))
                    if completed.model != model.response_model:
                        raise ValueError
                    model_usage(
                        model.response_model,
                        input_tokens=completed.usage.prompt_tokens,
                        output_tokens=completed.usage.completion_tokens,
                        embedding=False,
                    )
                    return completed
                finally:
                    await response.aclose()
        except (httpx.TimeoutException, TimeoutError):
            raise NodeFault("TIMEOUT", retryable=True, reason_code="LLM_TIMEOUT") from None
        except (OSError, httpx.TransportError):
            raise NodeFault(
                "HTTP_UNAVAILABLE", retryable=True, reason_code="LLM_UNAVAILABLE"
            ) from None
        except (ValidationError, ValueError, RecursionError):
            raise NodeFault("HTTP_INVALID_RESPONSE", reason_code="LLM_UNMETERED") from None


def content_of(response: Completion) -> str:
    if not isinstance(response.choices, list) or len(response.choices) != 1:
        raise ValueError("Expected one completion")
    choice = Choice.model_validate(response.choices[0])
    message = choice.message
    if (
        choice.finish_reason != "stop"
        or message.content is None
        or message.refusal is not None
        or message.tool_calls
        or message.function_call is not None
    ):
        raise ValueError("Provider returned no complete structured content")
    return message.content
