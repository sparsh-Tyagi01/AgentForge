"""Versioned static manifests. Runtime executors are supplied by their owning stages."""

from builtins import type as ClassType
from dataclasses import dataclass
from types import MappingProxyType
from typing import Annotated, Literal

from pydantic import Field, JsonValue, StringConstraints, field_validator

from app.core.contracts import Contract
from app.modules.agents.contracts import AGENT_CAPABILITY, AGENT_NODE, AGENT_SECONDS, AgentConfig
from app.modules.inference.contracts import CONFIGS, INFERENCE_CAPABILITY, NODE_TASKS
from app.modules.integrations.actions.contracts import SPECS
from app.modules.workflows.schemas import REFERENCE_PATTERN, Outcome, PortType
from app.security.egress import HTTP_READ, https_target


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


class ConstantConfig(Contract):
    value: JsonValue


class TransformConfig(Contract):
    operation: Literal["trim", "length", "keys"]


CaseKey = Annotated[str, StringConstraints(min_length=1, max_length=128)]


class SwitchConfig(Contract):
    cases: tuple[CaseKey, ...] = Field(min_length=1, max_length=4, strict=False)

    @field_validator("cases")
    @classmethod
    def unique_cases(cls, cases: tuple[str, ...]) -> tuple[str, ...]:
        if len(set(cases)) != len(cases):
            raise ValueError("Switch cases must be unique")
        return cases


class HttpConfig(Contract):
    url: str = Field(min_length=1, max_length=2048)

    @field_validator("url")
    @classmethod
    def validate_url(cls, url: str) -> str:
        https_target(url)
        return url


SWITCH_CASES: tuple[Literal["case0", "case1", "case2", "case3"], ...] = (
    "case0",
    "case1",
    "case2",
    "case3",
)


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
    max_attempts: int = 1
    retry_delay_seconds: int = 0
    executable: bool = True
    writes: bool = False


ERROR = Port("error", "error", "error")
EVENT = Port("event", "object")
MANUAL_INGRESS = (EVENT,)
INGRESS_TYPES = frozenset({"manual.trigger", "webhook.trigger", "cron.trigger"})
GITHUB_INGRESS = ("github.pr_trigger", "2")
PROVIDER_NODE_TYPES = {
    "github.pull_requests.read": ("github.read_pr", "2"),
    "github.pull_requests.comment": ("github.comment_pr", "1"),
    **{tool: (tool, "1") for tool in SPECS if not tool.startswith("github.")},
}
MANIFESTS = (
    Manifest(
        AGENT_NODE,
        AgentConfig,
        (Port("input", "string"),),
        (Port("output", "object"), ERROR),
        capability=AGENT_CAPABILITY,
        timeout_seconds=AGENT_SECONDS,
        writes=True,
    ),
    *(
        Manifest(
            node_type,
            CONFIGS[task],
            (Port("input", "string"),),
            (Port("output", "object"), ERROR),
            capability=INFERENCE_CAPABILITY,
            timeout_seconds=18,
            max_attempts=2,
            retry_delay_seconds=2,
        )
        for node_type, task in NODE_TASKS.items()
    ),
    Manifest("manual.trigger", EmptyConfig, outputs=(EVENT,), entry=True),
    Manifest("webhook.trigger", EmptyConfig, outputs=(EVENT,), entry=True),
    Manifest("cron.trigger", EmptyConfig, outputs=(EVENT,), entry=True),
    Manifest(
        GITHUB_INGRESS[0],
        GitHubConfig,
        outputs=(EVENT,),
        entry=True,
        version=GITHUB_INGRESS[1],
        capability="github.events.read",
        provider="github",
        scopes=("pull_requests:read",),
    ),
    *(
        Manifest(
            node_type,
            GitHubConfig,
            (Port("input", "object"),),
            (Port("output", "object"), ERROR),
            capability=tool,
            provider=spec.provider,
            scopes=(spec.scope,),
            version=version,
            timeout_seconds=20,
            max_attempts=1 if spec.write else 2,
            retry_delay_seconds=2,
            writes=spec.write,
        )
        for tool, (node_type, version) in PROVIDER_NODE_TYPES.items()
        for spec in [SPECS[tool]]
    ),
    Manifest(
        "github.pr_trigger",
        GitHubConfig,
        outputs=(EVENT,),
        entry=True,
        capability="github.events.read",
        provider="github",
        scopes=("pull_requests:read",),
        executable=False,
    ),
    Manifest(
        "github.read_pr",
        GitHubConfig,
        (Port("input", "object"),),
        (Port("output", "object"), ERROR),
        capability="github.pull_requests.read",
        provider="github",
        scopes=("pull_requests:read",),
        executable=False,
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
    Manifest(
        "data.constant", ConstantConfig, (Port("input", "json"),), (Port("output", "json"), ERROR)
    ),
    Manifest(
        "data.transform", TransformConfig, (Port("input", "json"),), (Port("output", "json"), ERROR)
    ),
    Manifest(
        "logic.switch",
        SwitchConfig,
        (Port("selector", "string"), Port("input", "json")),
        (
            *tuple(Port(case, "json", case) for case in SWITCH_CASES),
            Port("default", "json", "default"),
            ERROR,
        ),
    ),
    Manifest(
        "http.request",
        HttpConfig,
        outputs=(Port("output", "json"), ERROR),
        inputs=(Port("input", "json"),),
        capability=HTTP_READ,
        timeout_seconds=10,
        max_attempts=2,
        retry_delay_seconds=2,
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
    max_attempts: int = Field(default=1, ge=1, le=3)
    retry_delay_seconds: int = 0
    executable: bool = True
    ingress_schema: dict[str, JsonValue] | None = None
    side_effect: Literal["none", "read", "write"]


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
        max_attempts=manifest.max_attempts,
        retry_delay_seconds=manifest.retry_delay_seconds,
        executable=manifest.executable,
        ingress_schema=port_object_schema(MANUAL_INGRESS)
        if manifest.type in INGRESS_TYPES or (manifest.type, manifest.version) == GITHUB_INGRESS
        else None,
        side_effect="write" if manifest.writes else "read" if manifest.capability else "none",
    )
