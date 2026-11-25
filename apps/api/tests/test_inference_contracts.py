import asyncio
import json

import httpx
import pytest
from app.core.config import Settings
from app.modules.inference.client import LiteLLMProxy, Meter, content_of
from app.modules.inference.contracts import (
    ExtractionConfig,
    InferenceConfig,
    Model,
    SelectionConfig,
)
from app.modules.inference.prompts import parse, prepare
from app.modules.nodes.contracts import NodeFault
from pydantic import SecretStr, ValidationError
from test_node_sdk import Bytes

MODEL = Model(
    proxy_alias="bounded-model",
    response_model="expected-model",
    max_input_tokens=1024,
    max_output_tokens=64,
    input_microusd_per_million=100,
    output_microusd_per_million=200,
)


def test_strict_selections_and_prompt_revisions():
    with pytest.raises(ValidationError):
        SelectionConfig(model="text-v1", keys=["paid", "paid"])
    with pytest.raises(ValidationError):
        InferenceConfig(model="text-v1", prompt_version=2)
    config = SelectionConfig(model="text-v1", keys=["paid", "unpaid"])
    assert parse("classify", prepare("classify", config, "text"), '{"label":"paid"}') == {
        "label": "paid",
    }
    with pytest.raises(ValueError):
        parse("classify", prepare("classify", config, "text"), '{"label":"invented"}')
    extraction = ExtractionConfig(model="text-v1", keys=["amount"])
    with pytest.raises(ValueError):
        parse("extract", prepare("extract", extraction, "text"), '{"fields":{"extra":"value"}}')
    with pytest.raises(ValueError):
        prepare("summarize", config, "Bearer secret-payload-1234")


@pytest.mark.parametrize(
    "origin",
    [
        "http://models.example.net",
        "https://models.example.net:8080",
        "https://user:secret@models.example.net",
        "https://models.example.net/v1",
    ],
)
def test_inference_requires_a_trusted_https_origin(identity, origin):
    with pytest.raises(ValidationError):
        Settings.model_validate({**identity.settings.model_dump(), "litellm_origin": origin})


@pytest.mark.parametrize(
    "details",
    [
        {"total_tokens": 12},
        {"prompt_tokens": True},
        {"completion_tokens": -1},
        {"prompt_tokens_details": {"cached_tokens": 50}},
    ],
)
def test_meter_verifies_counters(details):
    with pytest.raises(ValidationError):
        Meter.model_validate(
            {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15, **details}
        )


def test_proxy_rejects_redirect_without_sending_key_to_another_host():
    seen = []

    def outbound(request):
        seen.append(request.url.host)
        return httpx.Response(302, headers={"Location": "https://foreign.invalid/"})

    prompt = prepare("summarize", InferenceConfig(model="text-v1"), "source")
    with pytest.raises(NodeFault, match="HTTP_REJECTED"):
        asyncio.run(
            LiteLLMProxy("https://models.example.net", httpx.MockTransport(outbound)).complete(
                MODEL, prompt, SecretStr("private-virtual-key")
            )
        )
    assert seen == ["models.example.net"]


def test_proxy_counts_usage_but_refuses_tool_call_content():
    def outbound(request):
        envelope = {
            "model": "expected-model",
            "usage": {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15},
            "choices": [
                {
                    "index": 0,
                    "finish_reason": "tool_calls",
                    "message": {
                        "role": "assistant",
                        "tool_calls": [{"function": {"name": "send"}}],
                    },
                }
            ],
        }
        return httpx.Response(
            200,
            headers={"content-type": "application/json"},
            stream=Bytes(json.dumps(envelope).encode()),
        )

    prompt = prepare("summarize", InferenceConfig(model="text-v1"), "source")
    result = asyncio.run(
        LiteLLMProxy("https://models.example.net", httpx.MockTransport(outbound)).complete(
            MODEL, prompt, SecretStr("private-virtual-key")
        )
    )
    assert result.usage.total_tokens == 15
    with pytest.raises(ValueError):
        content_of(result)
