from typing import Annotated, Literal

from pydantic import Field, JsonValue, StringConstraints, field_validator

from app.core.contracts import Contract

Identifier = Annotated[str, StringConstraints(pattern=r"^[A-Za-z][A-Za-z0-9_-]{0,63}$")]
NodeType = Annotated[str, StringConstraints(pattern=r"^[a-z][a-z0-9_.]{0,95}$")]
Version = Annotated[str, StringConstraints(pattern=r"^[1-9][0-9]{0,5}$")]
PortType = Literal["json", "object", "array", "string", "boolean", "integer", "error"]
Join = Literal["all_required", "all_active", "any_success"]
BranchPort = Literal["true", "false", "case0", "case1", "case2", "case3", "default"]
Outcome = Literal["success", "error", BranchPort]
MAX_NODES = 128
MAX_EDGES = 512
MAX_BODY_BYTES = 256 * 1024
MAX_FAN_IN = 32
MAX_DEPTH = 64
REFERENCE_PATTERN = r"^\{\{([A-Za-z][A-Za-z0-9_-]{0,63})\.([A-Za-z][A-Za-z0-9_-]{0,63})\}\}$"


class SettingsV1(Contract):
    timeout_seconds: int = Field(default=1800, ge=1, le=3600)
    max_parallel_nodes: int = Field(default=8, ge=1, le=32)


class NodePosition(Contract):
    x: int = Field(ge=-100000, le=100000)
    y: int = Field(ge=-100000, le=100000)


class NodeV1(Contract):
    id: Identifier
    type: NodeType
    version: Version
    config: dict[str, JsonValue]
    position: NodePosition | None = Field(default=None, exclude_if=lambda value: value is None)


class EdgeV1(Contract):
    source: Identifier
    source_port: Identifier
    target: Identifier
    target_port: Identifier


class WorkflowV1(Contract):
    schema_version: Literal[1]
    workflow_id: Identifier
    name: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=120)]
    nodes: tuple[NodeV1, ...] = Field(min_length=1, max_length=MAX_NODES, strict=False)
    edges: tuple[EdgeV1, ...] = Field(max_length=MAX_EDGES, strict=False)
    settings: SettingsV1 = Field(default_factory=SettingsV1)

    @field_validator("schema_version", mode="before")
    @classmethod
    def integer_version(cls, value: object) -> object:
        if type(value) is not int:
            raise ValueError("Schema version must be an integer")
        return value


class Issue(Contract):
    code: str
    path: str
    message: str


class Binding(Contract):
    target_port: str
    source: str
    source_port: str
    outcome: Outcome


class NodePlan(Contract):
    id: str
    type: str
    version: str
    join: Join
    dependencies: tuple[str, ...]
    bindings: tuple[Binding, ...]
    timeout_seconds: int


class Branch(Contract):
    node_id: str
    selected_port: BranchPort
    possible_nodes: tuple[str, ...]


class ExecutionLimits(Contract):
    node_count: int
    edge_count: int
    depth: int
    max_parallel_nodes: int
    deadline_seconds: int
    conservative_work_seconds: int


class CompiledWorkflow(Contract):
    schema_version: Literal[1] = 1
    compiler_version: Literal[1] = 1
    content_hash: str
    entry_node: str
    # Canonical JSON is immutable even in Python. No mutable graph state is shared.
    canonical_json: str
    topological_order: tuple[str, ...]
    nodes: tuple[NodePlan, ...]
    branches: tuple[Branch, ...]
    capabilities: tuple[str, ...]
    limits: ExecutionLimits


class CompilationResult(Contract):
    valid: bool
    errors: tuple[Issue, ...] = ()
    plan: CompiledWorkflow | None = None
