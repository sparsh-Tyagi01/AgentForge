from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import cast

from pydantic import JsonValue

from app.core.contracts import Contract
from app.modules.nodes.contracts import Completed, NodeContext, NodeFault, Waiting
from app.modules.workflows.registry import (
    SWITCH_CASES,
    ConstantConfig,
    DelayConfig,
    FailureConfig,
    FieldConfig,
    HttpConfig,
    MergeConfig,
    SwitchConfig,
    TransformConfig,
)
from app.security.egress import HttpAction, decode_json
from app.security.guardrails import model_data

Builtin = Callable[[Contract, NodeContext, datetime], Completed | Waiting]


@dataclass(frozen=True)
class DeterministicExecutor:
    operation: Builtin

    async def execute(
        self, config: Contract, ctx: NodeContext, now: datetime
    ) -> Completed | Waiting:
        return self.operation(config, ctx, now)


def deny(config: Contract, ctx: NodeContext, now: datetime) -> Completed:
    raise NodeFault("UNAUTHORIZED")


def manual(config: Contract, ctx: NodeContext, now: datetime) -> Completed:
    return Completed(outputs={"event": ctx.inputs["event"]})


def constant(config: Contract, ctx: NodeContext, now: datetime) -> Completed:
    return Completed(outputs={"output": cast(ConstantConfig, config).value})


def transform(config: Contract, ctx: NodeContext, now: datetime) -> Completed:
    operation = cast(TransformConfig, config).operation
    value = ctx.inputs["input"]
    if operation == "trim" and isinstance(value, str):
        return Completed(outputs={"output": value.strip()})
    if operation == "length" and isinstance(value, (list, dict, str)):
        return Completed(outputs={"output": len(value)})
    if operation == "keys" and isinstance(value, dict):
        keys: list[JsonValue] = list(sorted(value))
        return Completed(outputs={"output": keys})
    raise NodeFault("INVALID_VALUE")


def field(expected: type[str] | type[bool]) -> Builtin:
    def extract(config: Contract, ctx: NodeContext, now: datetime) -> Completed:
        source = ctx.inputs["input"]
        assert isinstance(source, dict)
        value = source.get(cast(FieldConfig, config).field)
        if type(value) is not expected:
            raise NodeFault("INVALID_VALUE")
        return Completed(outputs={"output": value})

    return extract


def parse_json(config: Contract, ctx: NodeContext, now: datetime) -> Completed:
    try:
        value = decode_json(cast(str, ctx.inputs["input"]))
    except (ValueError, RecursionError) as exc:
        raise NodeFault("INVALID_VALUE") from exc
    return Completed(outputs={"output": value})


def condition(config: Contract, ctx: NodeContext, now: datetime) -> Completed:
    if ctx.inputs["predicate"] is True:
        return Completed(outcome="true", outputs={"true": ctx.inputs["input"]})
    return Completed(outcome="false", outputs={"false": ctx.inputs["input"]})


def switch(config: Contract, ctx: NodeContext, now: datetime) -> Completed:
    selector = ctx.inputs["selector"]
    for case, match in zip(SWITCH_CASES, cast(SwitchConfig, config).cases, strict=False):
        if selector == match:
            return Completed(outcome=case, outputs={case: ctx.inputs["input"]})
    return Completed(outcome="default", outputs={"default": ctx.inputs["input"]})


def merge(config: Contract, ctx: NodeContext, now: datetime) -> Completed:
    items = ctx.inputs["items"]
    assert isinstance(items, list)
    if cast(MergeConfig, config).mode == "any_success":
        items = items[:1]
    return Completed(outputs={"output": items})


def delay(config: Contract, ctx: NodeContext, now: datetime) -> Completed | Waiting:
    due = ctx.resume_at or now + timedelta(seconds=cast(DelayConfig, config).seconds)
    if due >= ctx.deadline:
        raise NodeFault("DEADLINE_EXCEEDED")
    if now < due:
        return Waiting(resume_at=due)
    return Completed(outputs={"output": ctx.inputs["input"]})


def fail(config: Contract, ctx: NodeContext, now: datetime) -> Completed:
    raise NodeFault("NODE_FAILED", reason_code=cast(FailureConfig, config).code)


def wrap_error(config: Contract, ctx: NodeContext, now: datetime) -> Completed:
    return Completed(outputs={"output": ctx.inputs["input"]})


@dataclass(frozen=True)
class HttpExecutor:
    action: HttpAction | None

    async def execute(self, config: Contract, ctx: NodeContext, now: datetime) -> Completed:
        if self.action is None:
            raise NodeFault("UNAUTHORIZED")
        result = await self.action.get_json(ctx.organization_id, cast(HttpConfig, config).url)
        try:
            result = model_data(result)
        except (ValueError, RecursionError) as exc:
            raise NodeFault("INVALID_OUTPUT") from exc
        return Completed(outputs={"output": result})
