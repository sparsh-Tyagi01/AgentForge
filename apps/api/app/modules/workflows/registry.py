"""Versioned static manifests. Runtime executors are supplied by their owning stages."""

from builtins import type as ClassType
from dataclasses import dataclass
from types import MappingProxyType
from typing import Annotated, Literal

from pydantic import Field, JsonValue, StringConstraints

from app.core.contracts import Contract
from app.modules.workflows.schemas import REFERENCE_PATTERN, Outcome, PortType


class EmptyConfig(Contract):
    pass


class FieldConfig(Contract):
    field: Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9_-]{1,64}$")]


class MergeConfig(Contract):
    mode: Literal["all_active", "any_success"]


class DelayConfig(Contract):
    seconds: int = Field(ge=1, le=3600)


class FailureConfig(Contract):
    code: Annotated[str, StringConstraints(pattern=r"^[A-Z][A-Z0-9_]{0,63}$")]


class GitHubConfig(Contract):
    connection_id: Annotated[
        str,
        StringConstraints(
            pattern=r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$"
        ),
    ]


@dataclass(frozen=True)
class Port:
    name: str
    type: PortType
    outcome: Outcome = "success"
    variadic: bool = False


@dataclass(frozen=True)
class Manifest:
    type: str
    config: ClassType[Contract]
    inputs: tuple[Port, ...] = ()
    outputs: tuple[Port, ...] = ()
    entry: bool = False
    capability: str | None = None
    provider: str | None = None
    scopes: tuple[str, ...] = ()
    timeout_seconds: int = 5
    version: str = "1"


ERROR = Port("error", "error", "error")
EVENT = Port("event", "object")
MANIFESTS = (
    Manifest("manual.trigger", EmptyConfig, outputs=(EVENT,), entry=True),
    Manifest("webhook.trigger", EmptyConfig, outputs=(EVENT,), entry=True),
    Manifest("cron.trigger", EmptyConfig, outputs=(EVENT,), entry=True),
    Manifest(
        "github.pr_trigger",
        GitHubConfig,
        outputs=(EVENT,),
        entry=True,
        capability="github.events.read",
        provider="github",
        scopes=("pull_requests:read",),
    ),
    Manifest(
        "github.read_pr",
        GitHubConfig,
        (Port("input", "object"),),
        (Port("output", "object"), ERROR),
        capability="github.pull_requests.read",
        provider="github",
        scopes=("pull_requests:read",),
        timeout_seconds=30,
    ),
    Manifest(
        "data.boolean_field",
        FieldConfig,
        (Port("input", "object"),),
        (Port("output", "boolean"), ERROR),
    ),
    Manifest(
        "data.text_field",
        FieldConfig,
        (Port("input", "object"),),
        (Port("output", "string"), ERROR),
    ),
    Manifest(
        "data.json_parse", EmptyConfig, (Port("input", "string"),), (Port("output", "json"), ERROR)
    ),
    Manifest(
        "logic.condition",
        EmptyConfig,
        (Port("predicate", "boolean"), Port("input", "json")),
        (Port("true", "json", "true"), Port("false", "json", "false"), ERROR),
    ),
    Manifest(
        "logic.merge",
        MergeConfig,
        (Port("items", "json", variadic=True),),
        (Port("output", "array"), ERROR),
    ),
    Manifest("logic.delay", DelayConfig, (Port("input", "json"),), (Port("output", "json"), ERROR)),
    Manifest("control.fail", FailureConfig, (Port("input", "json"),), (ERROR,)),
    Manifest(
        "control.error", EmptyConfig, (Port("input", "error"),), (Port("output", "object"), ERROR)
    ),
)
REGISTRY = MappingProxyType({(manifest.type, manifest.version): manifest for manifest in MANIFESTS})


class PortDescription(Contract):
    name: str
    type: PortType
    outcome: Outcome
    variadic: bool


class NodeDescription(Contract):
    type: str
    version: str
    entry: bool
    inputs: tuple[PortDescription, ...]
    outputs: tuple[PortDescription, ...]
    config_schema: dict[str, JsonValue]
    input_schema: dict[str, JsonValue]
    output_schema: dict[str, JsonValue]
    capabilities: tuple[str, ...]
    credential_provider: str | None
    required_scopes: tuple[str, ...]
    timeout_seconds: int
    max_attempts: Literal[1] = 1
    side_effect: Literal["none", "read"]


def port_object_schema(ports: tuple[Port, ...]) -> dict[str, JsonValue]:
    properties: dict[str, JsonValue] = {}
    for port in ports:
        value: dict[str, JsonValue]
        if port.type == "json":
            value = {}
        elif port.type == "error":
            value = {
                "type": "object",
                "required": ["code"],
                "properties": {"code": {"type": "string"}},
            }
        else:
            value = {"type": port.type}
        properties[port.name] = (
            {"type": "array", "minItems": 1, "items": value} if port.variadic else value
        )
    return {
        "type": "object",
        "additionalProperties": False,
        "required": list(properties),
        "properties": properties,
    }


def output_schema(manifest: Manifest) -> dict[str, JsonValue]:
    outcomes = dict.fromkeys(port.outcome for port in manifest.outputs)
    variants: list[JsonValue] = [
        port_object_schema(tuple(port for port in manifest.outputs if port.outcome == outcome))
        for outcome in outcomes
    ]
    if len(variants) == 1:
        return port_object_schema(manifest.outputs)
    return {"oneOf": variants}


def describe(manifest: Manifest) -> NodeDescription:
    def port(item: Port) -> PortDescription:
        return PortDescription(
            name=item.name, type=item.type, outcome=item.outcome, variadic=item.variadic
        )

    config_schema = manifest.config.model_json_schema()
    properties = config_schema.setdefault("properties", {})
    for input_port in manifest.inputs:
        if not input_port.variadic:
            properties[input_port.name] = {"type": "string", "pattern": REFERENCE_PATTERN}
    return NodeDescription(
        type=manifest.type,
        version=manifest.version,
        entry=manifest.entry,
        inputs=tuple(map(port, manifest.inputs)),
        outputs=tuple(map(port, manifest.outputs)),
        config_schema=config_schema,
        input_schema=port_object_schema(manifest.inputs),
        output_schema=output_schema(manifest),
        capabilities=(manifest.capability,) if manifest.capability else (),
        credential_provider=manifest.provider,
        required_scopes=manifest.scopes,
        timeout_seconds=manifest.timeout_seconds,
        side_effect="read" if manifest.provider else "none",
    )
