"""Pure dependency resolution. Persist the selected inputs before publishing a delivery."""

from collections import defaultdict
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Literal

from pydantic import JsonValue

from app.modules.persistence.models import JsonObject
from app.modules.runs.contracts import NODE_DONE
from app.modules.workflows.schemas import Binding, NodePlan


@dataclass(frozen=True)
class Source:
    status: str
    outputs: JsonObject


def binding_state(binding: Binding, source: Source) -> Literal["open", "delivered", "skip", "lost"]:
    if source.status not in NODE_DONE:
        return "open"
    if source.status == "COMPLETED":
        return "delivered" if binding.source_port in source.outputs else "skip"
    if source.status == "FAILED":
        return "delivered" if binding.outcome == "error" and "error" in source.outputs else "lost"
    return "lost" if source.status == "CANCELLED" else "skip"


def resolve_inputs(
    node: NodePlan,
    sources: Mapping[str, Source],
) -> tuple[Literal["wait", "skip", "ready"], JsonObject]:
    states = [
        (binding, binding_state(binding, sources[binding.source])) for binding in node.bindings
    ]
    if node.join == "all_required" and any(state in {"skip", "lost"} for _, state in states):
        return "skip", {}
    values: dict[str, list[JsonValue]] = defaultdict(list)
    for binding, state in states:
        if state == "delivered":
            value = sources[binding.source].outputs[binding.source_port]
            if node.join == "any_success":
                return "ready", {binding.target_port: [value]}
            values[binding.target_port].append(value)
    if any(state == "open" for _, state in states):
        return "wait", {}
    if node.join != "all_required":
        if not values or any(state == "lost" for _, state in states):
            return "skip", {}
        return "ready", dict(values)
    return "ready", {port: items[0] for port, items in values.items()}
