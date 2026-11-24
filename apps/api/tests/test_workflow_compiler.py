import copy

import pytest
from app.modules.workflows.compiler import compile_workflow
from app.modules.workflows.schemas import WorkflowV1
from pydantic import ValidationError


def entry():
    return {
        "schema_version": 1,
        "workflow_id": "wf_1",
        "name": "Example",
        "nodes": [
            node("trigger", "manual.trigger"),
        ],
        "edges": [],
    }


def node(id_, type_, **config):
    return {"id": id_, "type": type_, "version": "1", "config": config}


def edge(source, source_port, target, target_port="input"):
    return dict(source=source, source_port=source_port, target=target, target_port=target_port)


def branched(mode="all_active"):
    graph = entry()
    graph["nodes"] += [
        node("flag", "data.boolean_field", field="enabled", input="{{trigger.event}}"),
        node("condition", "logic.condition"),
        node("left", "logic.delay", seconds=1),
        node("right", "logic.delay", seconds=1),
        node("join", "logic.merge", mode=mode),
        node("recover", "control.error"),
    ]
    graph["edges"] = [
        edge("trigger", "event", "flag"),
        edge("trigger", "event", "condition"),
        edge("flag", "output", "condition", "predicate"),
        edge("condition", "true", "left"),
        edge("condition", "false", "right"),
        edge("left", "output", "join", "items"),
        edge("right", "output", "join", "items"),
        edge("flag", "error", "recover"),
    ]
    return graph


def compile_doc(document, *, allow=lambda manifest, id_: False):
    return compile_workflow(WorkflowV1.model_validate(document), allow=allow)


@pytest.mark.parametrize("mode", ["all_active", "any_success"])
def test_plan_is_deterministic_and_branch_reachability_selects_ports(mode):
    document = branched(mode)
    plan = compile_doc(document).plan
    assert plan.topological_order.index("condition") < plan.topological_order.index("join")
    assert plan.topological_order[0] == "trigger"
    assert plan.limits.depth == 5
    outcomes = {branch.selected_port: set(branch.possible_nodes) for branch in plan.branches}
    assert {"left", "join"} <= outcomes["true"] and "right" not in outcomes["true"]
    assert {"right", "join"} <= outcomes["false"] and "left" not in outcomes["false"]
    nodes = {item.id: item for item in plan.nodes}
    assert nodes["recover"].bindings[0].outcome == "error"
    assert nodes["join"].join == mode
    assert nodes["join"].dependencies == ("left", "right")
    reordered = dict(reversed(list(document.items())))
    assert compile_doc(reordered).plan == plan
    with pytest.raises(ValidationError):
        plan.entry_node = "changed"
    changed = copy.deepcopy(document)
    changed["name"] = "Different"
    assert compile_doc(changed).plan.content_hash != plan.content_hash


@pytest.mark.parametrize(
    "case,code",
    [
        ("cycle", "cycle"),
        ("wrong_type", "incompatible_port"),
        ("reference", "inaccessible_reference"),
        ("unknown", "unknown_node_version"),
        ("config", "invalid_config"),
        ("expression", "invalid_reference"),
        ("duplicates", "duplicate_node"),
        ("port", "unknown_port"),
        ("edge", "duplicate_edge"),
        ("entry", "entry_count"),
        ("missing", "missing_input"),
        ("secret", "unsafe_document"),
        ("two_sources", "multiple_sources"),
        ("delay", "timeout_limit"),
    ],
)
def test_structured_graph_failures(case, code):
    graph = branched()
    match case:
        case "cycle":
            graph["edges"][1] = edge("join", "output", "condition")
        case "wrong_type":
            graph["edges"][2] = edge("trigger", "event", "condition", "predicate")
        case "reference":
            graph["nodes"][1]["config"]["input"] = "{{join.output}}"
        case "unknown":
            graph["nodes"][1]["version"] = "999"
        case "config":
            graph["nodes"][3]["config"]["seconds"] = True
        case "expression":
            graph["nodes"][1]["config"]["input"] = "prefix {{trigger.event}}"
        case "duplicates":
            graph["nodes"].append(graph["nodes"][0])
        case "port":
            graph["edges"][0]["source_port"] = "unknown"
        case "edge":
            graph["edges"].append(graph["edges"][0])
        case "entry":
            graph["nodes"].append(node("other", "cron.trigger"))
        case "missing":
            graph["edges"].pop(2)
        case "secret":
            graph["nodes"][1]["config"]["refresh_token"] = "private-literal"
        case "two_sources":
            graph["edges"].append(edge("trigger", "event", "left"))
        case "delay":
            graph["settings"] = {"timeout_seconds": 1}
            graph["nodes"][3]["config"]["seconds"] = 2
    result = compile_doc(graph)
    assert not result.valid and result.plan is None
    assert code in {issue.code for issue in result.errors}
    assert "private-literal" not in result.model_dump_json()


def test_exact_capability_check_is_required_and_inventory_is_static():
    graph = entry()
    graph["nodes"][0] = node(
        "trigger", "github.pr_trigger", connection_id="12345678-1234-1234-1234-123456789abc"
    )
    assert compile_doc(graph).errors[0].code == "unauthorized_node"
    assert compile_doc(graph, allow=lambda m, id_: m.provider == "github").plan.capabilities == (
        "github.events.read",
    )


@pytest.mark.parametrize("version", [True, "1", 1.0, 2])
def test_schema_rejects_invalid_version(version):
    graph = entry()
    graph["schema_version"] = version
    with pytest.raises(ValidationError):
        WorkflowV1.model_validate(graph)


def test_depth_limit():
    graph = entry()
    previous, port = "trigger", "event"
    for index in range(64):
        id_ = f"delay{index}"
        graph["nodes"].append(node(id_, "logic.delay", seconds=1))
        graph["edges"].append(edge(previous, port, id_))
        previous, port = id_, "output"
    assert compile_doc(graph).errors[0].code == "depth_limit"


def test_fan_in_limit():
    graph = entry()
    graph["nodes"].append(node("join", "logic.merge", mode="all_active"))
    for index in range(33):
        id_ = f"delay{index}"
        graph["nodes"].append(node(id_, "logic.delay", seconds=1))
        graph["edges"] += [edge("trigger", "event", id_), edge(id_, "output", "join", "items")]
    assert compile_doc(graph).errors[0].code == "fan_in_limit"


def test_rejects_required_inputs_from_disjoint_conditional_paths():
    graph = branched()
    graph["nodes"] += [
        node("leftError", "control.error"),
        node("leftFlag", "data.boolean_field", field="enabled"),
        node("impossible", "logic.condition"),
    ]
    graph["edges"] += [
        edge("left", "error", "leftError"),
        edge("leftError", "output", "leftFlag"),
        edge("leftFlag", "output", "impossible", "predicate"),
        edge("right", "output", "impossible"),
    ]
    result = compile_doc(graph)
    assert not result.valid
    assert any(issue.code == "unreachable_branch" for issue in result.errors)


def test_unknown_endpoint_and_self_cycle():
    graph = entry()
    graph["nodes"].append(node("delay", "logic.delay", seconds=1))
    graph["edges"] = [edge("missing", "output", "delay")]
    assert compile_doc(graph).errors[0].code == "unknown_endpoint"
    graph["edges"] = [edge("delay", "output", "delay")]
    assert compile_doc(graph).errors[0].code == "cycle"


def test_manifest_schemas_distinguish_variadic_inputs_and_exclusive_outputs():
    from app.modules.workflows.registry import REGISTRY, describe

    merge = describe(REGISTRY["logic.merge", "1"])
    assert merge.input_schema["properties"]["items"]["type"] == "array"
    condition = describe(REGISTRY["logic.condition", "1"])
    variants = condition.output_schema["oneOf"]
    assert [variant["required"] for variant in variants] == [["true"], ["false"], ["error"]]
    assert condition.config_schema["properties"]["predicate"]["type"] == "string"


def test_switch_selectable_ports_are_configured_and_analyzed():
    graph = entry()
    graph["nodes"] += [
        node("selector", "data.text_field", field="key"),
        node("switch", "logic.switch", cases=["small"]),
        node("case", "data.constant", value=10),
        node("fallback", "data.transform", operation="length"),
    ]
    graph["edges"] = [
        edge("trigger", "event", "selector"),
        edge("trigger", "event", "switch"),
        edge("selector", "output", "switch", "selector"),
        edge("switch", "case0", "case"),
        edge("switch", "default", "fallback"),
    ]
    plan = compile_doc(graph).plan
    assert plan is not None
    branches = {branch.selected_port: branch.possible_nodes for branch in plan.branches}
    assert "case" in branches["case0"] and "fallback" not in branches["case0"]
    assert "fallback" in branches["default"] and "case" not in branches["default"]
    graph["edges"][3]["source_port"] = "case1"
    assert compile_doc(graph).errors[0].code == "unknown_port"
