"""Validated single-attempt boundary for trusted workflow runtime callers."""

import asyncio
import json
import logging
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from types import GenericAlias, MappingProxyType
from typing import Any
from uuid import UUID

from pydantic import ConfigDict, Field, JsonValue, ValidationError, create_model

from app.core.config import Settings
from app.core.contracts import Contract
from app.modules.agents.contracts import AGENT_NODE
from app.modules.inference.contracts import NODE_TASKS
from app.modules.nodes import builtins
from app.modules.nodes.contracts import (
    Completed,
    ErrorCode,
    Failed,
    JsonObject,
    NodeContext,
    NodeError,
    NodeExecutor,
    NodeFault,
    NodeResult,
    Waiting,
)
from app.modules.persistence.validation import validate_credential_free
from app.modules.workflows.registry import (
    GITHUB_INGRESS,
    INGRESS_TYPES,
    MANUAL_INGRESS,
    PROVIDER_NODE_TYPES,
    REGISTRY,
    Manifest,
    Port,
)
from app.modules.workflows.schemas import MAX_FAN_IN, Outcome, PortType
from app.security.egress import HttpAction

logger = logging.getLogger("agentforge")
MAX_VALUE_BYTES = 64 * 1024
EXECUTORS = MappingProxyType(
    {
        **{(kind, "1"): builtins.manual for kind in INGRESS_TYPES},
        GITHUB_INGRESS: builtins.manual,
        ("data.constant", "1"): builtins.constant,
        ("data.transform", "1"): builtins.transform,
        ("data.boolean_field", "1"): builtins.field(bool),
        ("data.text_field", "1"): builtins.field(str),
        ("data.json_parse", "1"): builtins.parse_json,
        ("logic.condition", "1"): builtins.condition,
        ("logic.switch", "1"): builtins.switch,
        ("logic.merge", "1"): builtins.merge,
        ("logic.delay", "1"): builtins.delay,
        ("control.fail", "1"): builtins.fail,
        ("control.error", "1"): builtins.wrap_error,
    }
)


def utc_now() -> datetime:
    return datetime.now(UTC)


def value_guard(value: JsonObject) -> None:
    validate_credential_free(value)
    encoded = json.dumps(value, ensure_ascii=True, allow_nan=False)
    if len(encoded) > MAX_VALUE_BYTES:
        raise ValueError("Node data exceeds the inline limit")


PORT_TYPES: dict[PortType, Any] = {
    "json": JsonValue,
    "object": JsonObject,
    "array": list[JsonValue],
    "string": str,
    "boolean": bool,
    "integer": int,
    "error": NodeError,
}


def port_model(name: str, ports: tuple[Port, ...]) -> type[Contract]:
    fields: dict[str, Any] = {}
    for port in ports:
        annotation = PORT_TYPES[port.type]
        if port.variadic:
            fields[port.name] = (
                GenericAlias(list, annotation),
                Field(min_length=1, max_length=MAX_FAN_IN),
            )
        else:
            fields[port.name] = (annotation, Field())
    return create_model(
        name, __base__=Contract, __config__=ConfigDict(hide_input_in_errors=True), **fields
    )


@dataclass(frozen=True)
class NodeDefinition:
    manifest: Manifest
    executor: NodeExecutor
    input_model: type[Contract]
    output_models: Mapping[Outcome, type[Contract]]


def definition(manifest: Manifest, executor: NodeExecutor) -> NodeDefinition:
    name = manifest.type.replace(".", "_") + "_" + manifest.version
    output_models = {
        outcome: port_model(
            name + "_" + outcome,
            tuple(port for port in manifest.outputs if port.outcome == outcome),
        )
        for outcome in dict.fromkeys(port.outcome for port in manifest.outputs)
    }
    inputs = manifest.inputs
    if manifest.type in INGRESS_TYPES or (manifest.type, manifest.version) == GITHUB_INGRESS:
        # The trusted trigger ingress supplies this object, not a graph edge.
        inputs = MANUAL_INGRESS
    return NodeDefinition(
        manifest, executor, port_model(name + "_input", inputs), MappingProxyType(output_models)
    )


class NodeRuntime:
    def __init__(
        self,
        settings: Settings,
        *,
        clock: Callable[[], datetime] = utc_now,
        http_action: HttpAction | None = None,
        provider_action: NodeExecutor | None = None,
        inference_action: NodeExecutor | None = None,
    ) -> None:
        definitions = {
            key: definition(REGISTRY[key], builtins.DeterministicExecutor(operation))
            for key, operation in EXECUTORS.items()
        }
        key = ("http.request", "1")
        definitions[key] = definition(REGISTRY[key], builtins.HttpExecutor(http_action))
        for key in PROVIDER_NODE_TYPES.values():
            definitions[key] = definition(
                REGISTRY[key], provider_action or builtins.DeterministicExecutor(builtins.deny)
            )
        for kind in NODE_TASKS:
            inference_key = (kind, "1")
            definitions[inference_key] = definition(
                REGISTRY[inference_key],
                inference_action or builtins.DeterministicExecutor(builtins.deny),
            )
        agent_key = (AGENT_NODE, "1")
        definitions[agent_key] = definition(
            REGISTRY[agent_key], builtins.DeterministicExecutor(builtins.deny)
        )
        self.registry = MappingProxyType(definitions)
        self._clock = clock

    async def execute(
        self, node_type: str, version: str, config: JsonObject, ctx: NodeContext
    ) -> NodeResult:
        node = self.registry.get((node_type, version))
        if node is None:
            return Failed(error=NodeError(code="UNKNOWN_NODE"))
        manifest = node.manifest
        if manifest.capability and manifest.capability not in ctx.capability_grants:
            return Failed(error=NodeError(code="UNAUTHORIZED"))
        if ctx.attempt_number > manifest.max_attempts:
            return Failed(error=NodeError(code="ATTEMPT_LIMIT"))
        if ctx.resume_at is not None and node_type != "logic.delay":
            return Failed(error=NodeError(code="INVALID_INPUT"))
        try:
            value_guard(config)
            parsed = manifest.config.model_validate(config)
        except (ValueError, RecursionError):
            return Failed(error=NodeError(code="INVALID_CONFIG"))
        try:
            value_guard(ctx.inputs)
            validated_inputs = node.input_model.model_validate(ctx.inputs)
            ctx = ctx.model_copy(update={"inputs": validated_inputs.model_dump(mode="json")})
        except (ValueError, RecursionError):
            return Failed(error=NodeError(code="INVALID_INPUT"))
        now = self._clock()
        remaining = (ctx.deadline - now).total_seconds()
        if remaining <= 0:
            return Failed(error=NodeError(code="DEADLINE_EXCEEDED"))
        try:
            async with asyncio.timeout(min(manifest.timeout_seconds, remaining)):
                result = await node.executor.execute(parsed, ctx, now)
        except TimeoutError:
            return self._failure(node, ctx, "TIMEOUT", retryable=True)
        except NodeFault as exc:
            return self._failure(
                node,
                ctx,
                exc.error.code,
                retryable=exc.error.retryable,
                reason_code=exc.error.reason_code,
                retry_after_seconds=exc.retry_after_seconds,
            )
        except ValidationError:
            return Failed(error=NodeError(code="INVALID_OUTPUT"))
        except Exception:
            logger.error("node_execution_failed", extra={"dependency": manifest.type})
            return Failed(error=NodeError(code="INTERNAL_ERROR"))
        if ctx.deadline <= self._clock():
            return Failed(error=NodeError(code="DEADLINE_EXCEEDED"))
        if isinstance(result, Completed):
            validator = node.output_models.get(result.outcome)
            try:
                if validator is None or result.outcome == "error":
                    raise ValueError("Invalid completion outcome")
                value_guard(result.outputs)
                validator.model_validate(result.outputs)
                prefix = f"artifact://{ctx.organization_id}/"
                for ref in result.artifact_refs:
                    if not ref.startswith(prefix) or str(
                        UUID(ref.removeprefix(prefix))
                    ) != ref.removeprefix(prefix):
                        raise ValueError("Invalid tenant artifact reference")
            except (ValueError, RecursionError):
                return Failed(error=NodeError(code="INVALID_OUTPUT"))
            return result
        if (
            isinstance(result, Waiting)
            and node_type == "logic.delay"
            and result.resume_at < ctx.deadline
        ):
            return result
        return Failed(error=NodeError(code="INVALID_OUTPUT"))

    def _failure(
        self,
        node: NodeDefinition,
        ctx: NodeContext,
        code: ErrorCode,
        *,
        retryable: bool,
        reason_code: str | None = None,
        retry_after_seconds: int = 0,
    ) -> Failed:
        policy = node.manifest
        due = self._clock() + timedelta(
            seconds=max(policy.retry_delay_seconds, retry_after_seconds)
        )
        retry = retryable and ctx.attempt_number < policy.max_attempts and due < ctx.deadline
        return Failed(
            error=NodeError(code=code, retryable=retry, reason_code=reason_code),
            retry_at=due if retry else None,
        )
