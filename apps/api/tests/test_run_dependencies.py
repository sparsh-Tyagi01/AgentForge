import pytest
from app.modules.runs.dependencies import Source, resolve_inputs
from app.modules.workflows.schemas import Binding, NodePlan


def join(mode, *bindings):
    return NodePlan(
        id="join",
        type="logic.merge",
        version="1",
        join=mode,
        dependencies=tuple(binding.source for binding in bindings),
        bindings=bindings,
        timeout_seconds=1,
    )


def binding(source, *, port="output", outcome="success", target="items"):
    return Binding(source=source, source_port=port, outcome=outcome, target_port=target)


@pytest.mark.parametrize("mode", ["all_active", "any_success", "all_required"])
def test_join_without_a_delivered_value_is_skipped(mode):
    plan = join(mode, binding("omitted"), binding("skipped"))
    sources = {"omitted": Source("COMPLETED", {}), "skipped": Source("SKIPPED", {})}
    assert resolve_inputs(plan, sources) == ("skip", {})


def test_all_active_waits_and_excludes_unselected_branch():
    plan = join("all_active", binding("left"), binding("right"), binding("other"))
    sources = {
        "left": Source("COMPLETED", {"output": None}),
        "right": Source("RUNNING", {}),
        "other": Source("SKIPPED", {}),
    }
    assert resolve_inputs(plan, sources) == ("wait", {})
    sources["right"] = Source("COMPLETED", {"output": 10})
    assert resolve_inputs(plan, sources) == ("ready", {"items": [None, 10]})
    sources["right"] = Source("FAILED", {"error": {"code": "TIMEOUT"}})
    assert resolve_inputs(plan, sources) == ("skip", {})


def test_any_success_uses_first_available_then_canonical_binding_order():
    plan = join("any_success", binding("a"), binding("b"))
    sources = {"a": Source("RUNNING", {}), "b": Source("COMPLETED", {"output": 2})}
    assert resolve_inputs(plan, sources) == ("ready", {"items": [2]})
    sources["a"] = Source("COMPLETED", {"output": 1})
    assert resolve_inputs(plan, sources) == ("ready", {"items": [1]})


def test_error_is_delivered_only_to_the_error_edge():
    source = {"a": Source("FAILED", {"error": {"code": "TIMEOUT"}})}
    success = join("all_required", binding("a", target="input"))
    error = join("all_required", binding("a", port="error", outcome="error", target="input"))
    assert resolve_inputs(success, source) == ("skip", {})
    assert resolve_inputs(error, source) == ("ready", {"input": {"code": "TIMEOUT"}})
