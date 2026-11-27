"""Deterministic compilation from bounded, untrusted workflow documents."""

import hashlib
import json
import re
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass
from typing import cast

from pydantic import ValidationError

from app.modules.agents.contracts import AgentConfig
from app.modules.inference.contracts import InferenceConfig
from app.modules.persistence.validation import CredentialMaterialError, validate_credential_free
from app.modules.workflows.registry import (
    REGISTRY,
    SWITCH_CASES,
    HttpConfig,
    Manifest,
    Port,
    SwitchConfig,
)
from app.modules.workflows.schemas import (
    MAX_DEPTH,
    MAX_FAN_IN,
    REFERENCE_PATTERN,
    Binding,
    Branch,
    BranchPort,
    CompilationResult,
    CompiledWorkflow,
    ExecutionLimits,
    Issue,
    Join,
    NodePlan,
    Outcome,
    WorkflowV1,
)

REFERENCE = re.compile(REFERENCE_PATTERN)
CapabilityCheck = Callable[[Manifest, str], bool]


@dataclass(frozen=True)
class ResolvedNode:
    manifest: Manifest
    join: Join
    timeout_seconds: int
    branches: tuple[BranchPort, ...]


def compatible(source: Port, target: Port) -> bool:
    return source.type == target.type or (target.type == "json" and source.type != "error")


def contains_expression(value: object) -> bool:
    if isinstance(value, str):
        return any(marker in value for marker in ("{{", "}}", "${"))
    if isinstance(value, dict):
        return any(
            contains_expression(key) or contains_expression(item) for key, item in value.items()
        )
    if isinstance(value, list):
        return any(map(contains_expression, value))
    return False


def compile_workflow(graph: WorkflowV1, *, allow: CapabilityCheck) -> CompilationResult:
    issues: list[Issue] = []

    def issue(code: str, path: str, message: str) -> None:
        if len(issues) < 64:
            issues.append(Issue(code=code, path=path, message=message))

    def rejected() -> CompilationResult:
        return CompilationResult(valid=False, errors=tuple(issues))

    try:
        # JSON mode converts the typed tuple envelope to the JSON array representation.
        data = graph.model_dump(mode="json")
        validate_credential_free(data)
        canonical = json.dumps(
            data, sort_keys=True, separators=(",", ":"), ensure_ascii=True, allow_nan=False
        )
    except CredentialMaterialError:
        issue("unsafe_document", "", "Workflow contains credential material or exceeds JSON limits")
        return rejected()
    except (ValueError, RecursionError):
        issue("invalid_json_value", "", "Workflow must contain finite JSON values")
        return rejected()

    resolved: dict[str, ResolvedNode] = {}
    references: dict[tuple[str, str], tuple[str, str, str]] = {}
    indices: dict[str, int] = {}
    entries: list[str] = []
    if contains_expression(graph.name):
        issue(
            "invalid_reference", "/name", "Expressions are only allowed as explicit input bindings"
        )
    for index, node in enumerate(graph.nodes):
        path = f"/nodes/{index}"
        if node.id in indices:
            issue("duplicate_node", path + "/id", "Node IDs must be unique")
            continue
        indices[node.id] = index
        manifest = REGISTRY.get((node.type, node.version))
        if manifest is None:
            issue("unknown_node_version", path, "Unknown node type or version")
            continue
        config = dict(node.config)
        for port in manifest.inputs:
            if port.name not in config:
                continue
            value = config.pop(port.name)
            ref = REFERENCE.fullmatch(value) if isinstance(value, str) else None
            ref_path = f"{path}/config/{port.name}"
            if ref is None or port.variadic:
                issue(
                    "invalid_reference", ref_path, "Expected one whole-value node output reference"
                )
            else:
                references[node.id, port.name] = (ref[1], ref[2], ref_path)
        if contains_expression(config):
            issue(
                "invalid_reference",
                path + "/config",
                "Expressions are forbidden in node configuration",
            )
        try:
            parsed = manifest.config.model_validate(config)
        except ValidationError as exc:
            for error in exc.errors()[:64]:
                field = error["loc"][0] if error["loc"] else None
                suffix = f"/{field}" if field in manifest.config.model_fields else ""
                issue(
                    "invalid_config",
                    path + "/config" + suffix,
                    "Configuration does not match the node manifest",
                )
            continue
        if isinstance(parsed, AgentConfig):
            if not allow(manifest, parsed.model):
                issue("unauthorized_node", path + "/config/model", "Agent model is unavailable")
            if any(not allow(manifest, f"document|{doc}") for doc in parsed.knowledge_documents):
                issue(
                    "unauthorized_node",
                    path + "/config/knowledge_documents",
                    "Knowledge document is unavailable",
                )
            for agent_tool in parsed.tools.values():
                if not allow(manifest, f"{agent_tool.action}|{agent_tool.connection_id}"):
                    issue(
                        "unauthorized_node",
                        path + "/config/tools",
                        "Agent tool binding is unavailable",
                    )
                    break
        elif manifest.capability:
            if isinstance(parsed, HttpConfig):
                authorization_field = "url"
            elif isinstance(parsed, InferenceConfig):
                authorization_field = "model"
            else:
                authorization_field = "connection_id"
            if not allow(manifest, parsed.model_dump()[authorization_field]):
                issue(
                    "unauthorized_node",
                    path + "/config/" + authorization_field,
                    "Required capability or destination is unavailable",
                )
        join: Join = "all_required"
        if node.type == "logic.merge":
            join = cast(Join, parsed.model_dump()["mode"])
        timeout = manifest.timeout_seconds
        if node.type == "logic.delay":
            timeout = int(parsed.model_dump()["seconds"])
            if timeout > graph.settings.timeout_seconds:
                issue("timeout_limit", path + "/config/seconds", "Delay exceeds workflow deadline")
        branch_ports: tuple[BranchPort, ...] = ()
        if node.type == "logic.condition":
            branch_ports = ("true", "false")
        if isinstance(parsed, SwitchConfig):
            branch_ports = (*SWITCH_CASES[: len(parsed.cases)], "default")
        resolved[node.id] = ResolvedNode(manifest, join, timeout, branch_ports)
        if manifest.entry:
            entries.append(node.id)
    if len(entries) != 1:
        issue("entry_count", "/nodes", "Exactly one entry trigger is required")
    if issues:
        return rejected()

    incoming: dict[str, list[Binding]] = {node_id: [] for node_id in resolved}
    outgoing: dict[str, list[str]] = {node_id: [] for node_id in resolved}
    seen_edges: set[tuple[str, str, str, str]] = set()
    fed_ports: set[tuple[str, str]] = set()
    port_sources: dict[tuple[str, str], tuple[str, str]] = {}
    for index, edge in enumerate(graph.edges):
        path = f"/edges/{index}"
        source, target = resolved.get(edge.source), resolved.get(edge.target)
        if source is None or target is None:
            issue("unknown_endpoint", path, "Edge endpoint does not exist")
            continue
        output = next((p for p in source.manifest.outputs if p.name == edge.source_port), None)
        input_port = next((p for p in target.manifest.inputs if p.name == edge.target_port), None)
        if output is not None and output.outcome not in ("success", "error", *source.branches):
            output = None
        if output is None or input_port is None:
            issue("unknown_port", path, "Edge must connect a declared output to a declared input")
            continue
        key = (edge.source, edge.source_port, edge.target, edge.target_port)
        target_key = (edge.target, edge.target_port)
        if key in seen_edges:
            issue("duplicate_edge", path, "Duplicate edge")
        elif target_key in fed_ports and not input_port.variadic:
            issue("multiple_sources", path, "Input accepts only one source")
        elif not compatible(output, input_port):
            issue("incompatible_port", path, "Output type is incompatible with input type")
        elif len(incoming[edge.target]) >= MAX_FAN_IN:
            issue("fan_in_limit", path, "Node has too many incoming edges")
        else:
            seen_edges.add(key)
            fed_ports.add(target_key)
            port_sources[target_key] = (edge.source, edge.source_port)
            incoming[edge.target].append(
                Binding(
                    target_port=edge.target_port,
                    source=edge.source,
                    source_port=edge.source_port,
                    outcome=output.outcome,
                )
            )
            outgoing[edge.source].append(edge.target)
    for (target_id, input_name), (source_id, output_name, path) in references.items():
        if port_sources.get((target_id, input_name)) != (source_id, output_name):
            issue("inaccessible_reference", path, "Reference must match the input's incoming edge")
    for node_id, node_info in resolved.items():
        for required in node_info.manifest.inputs:
            if (node_id, required.name) not in fed_ports:
                issue(
                    "missing_input", f"/nodes/{indices[node_id]}", "Required input is unconnected"
                )
    if issues:
        return rejected()

    # Kahn traversal uses document ordering for ties and visits each edge once.
    indegree = {node_id: len(bindings) for node_id, bindings in incoming.items()}
    queue = deque(node_id for node_id, count in indegree.items() if count == 0)
    order: list[str] = []
    depth: dict[str, int] = {}
    while queue:
        node_id = queue.popleft()
        order.append(node_id)
        depth[node_id] = 1 + max((depth[b.source] for b in incoming[node_id]), default=0)
        for dependent in outgoing[node_id]:
            indegree[dependent] -= 1
            if indegree[dependent] == 0:
                queue.append(dependent)
    if len(order) != len(resolved):
        issue("cycle", "/edges", "Workflow contains a directed cycle")
        return rejected()
    if order[0] != entries[0] or any(not incoming[n] for n in order[1:]):
        issue("unreachable_node", "/nodes", "Every node must be reachable from the entry trigger")
    if max(depth.values()) > MAX_DEPTH:
        issue("depth_limit", "/edges", "Workflow exceeds maximum dependency depth")
    if issues:
        return rejected()

    plans = tuple(
        NodePlan(
            id=node_id,
            type=resolved[node_id].manifest.type,
            version=resolved[node_id].manifest.version,
            join=resolved[node_id].join,
            dependencies=tuple(dict.fromkeys(b.source for b in incoming[node_id])),
            bindings=tuple(incoming[node_id]),
            timeout_seconds=resolved[node_id].timeout_seconds,
        )
        for node_id in order
    )

    # Required inputs from mutually exclusive outcomes cannot activate together.
    for plan in plans:
        if plan.join != "all_required":
            continue
        choices: dict[str, Outcome] = {}
        for binding in plan.bindings:
            if choices.setdefault(binding.source, binding.outcome) != binding.outcome:
                issue(
                    "exclusive_inputs",
                    f"/nodes/{indices[plan.id]}",
                    "Required inputs depend on mutually exclusive outputs",
                )
                break
    if issues:
        return rejected()

    branches: list[Branch] = []
    for plan in plans:
        if not resolved[plan.id].branches:
            continue
        reachable = set(possible_nodes(plans, plan.id, "error"))
        for selected in resolved[plan.id].branches:
            branch_nodes = possible_nodes(plans, plan.id, selected)
            reachable.update(branch_nodes)
            branches.append(
                Branch(
                    node_id=plan.id,
                    selected_port=selected,
                    possible_nodes=branch_nodes,
                )
            )

        for node_id in order:
            if node_id not in reachable:
                issue(
                    "unreachable_branch",
                    f"/nodes/{indices[node_id]}",
                    "No outcome of the branch node can activate this node",
                )
    if issues:
        return rejected()

    capabilities = {cap for node in resolved.values() if (cap := node.manifest.capability)}
    return CompilationResult(
        valid=True,
        plan=CompiledWorkflow(
            content_hash=hashlib.sha256(
                b"agentforge/compiler/1\0" + canonical.encode()
            ).hexdigest(),
            entry_node=entries[0],
            canonical_json=canonical,
            topological_order=tuple(order),
            nodes=plans,
            branches=tuple(branches),
            capabilities=tuple(sorted(capabilities)),
            limits=ExecutionLimits(
                node_count=len(order),
                edge_count=len(graph.edges),
                depth=max(depth.values()),
                max_parallel_nodes=min(graph.settings.max_parallel_nodes, len(order)),
                deadline_seconds=graph.settings.timeout_seconds,
                conservative_work_seconds=sum(
                    node.timeout_seconds * node.manifest.max_attempts
                    + node.manifest.retry_delay_seconds * (node.manifest.max_attempts - 1)
                    for node in resolved.values()
                ),
            ),
        ),
    )


def possible_nodes(
    plans: tuple[NodePlan, ...], condition: str, selected: Outcome
) -> tuple[str, ...]:
    """Overapproximation under one successful condition choice; other outcomes remain open."""
    possible: dict[str, bool] = {}
    for node in plans:
        active = [
            possible[binding.source]
            and (binding.source != condition or binding.outcome == selected)
            for binding in node.bindings
        ]
        possible[node.id] = all(active) if node.join == "all_required" else any(active)
    return tuple(node_id for node_id, reachable in possible.items() if reachable)
