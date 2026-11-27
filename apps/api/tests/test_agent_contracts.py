import asyncio

import pytest
from app.modules.agents.contracts import AgentConfig, Checkpoint, Decision
from app.modules.agents.graph import State, resume
from app.modules.nodes.contracts import NodeError
from pydantic import ValidationError


def test_agent_tool_bindings_are_typed_and_bounded():
    binding = {
        "action": "sheets.read_values",
        "connection_id": "11111111-1111-4111-8111-111111111111",
        "arguments": {},
    }
    assert AgentConfig.model_validate({"model": "text-v1", "tools": {"read": binding}}).tools
    with pytest.raises(ValidationError):
        AgentConfig.model_validate(
            {"model": "text-v1", "tools": {f"t{i}": binding for i in range(5)}}
        )
    for invalid in (
        dict(binding, action="http.request.read"),
        dict(binding, arguments={"recipient": "other"}),
        dict(binding, connection_id="bad"),
    ):
        with pytest.raises(ValidationError):
            AgentConfig.model_validate({"model": "text-v1", "tools": {"read": invalid}})


@pytest.mark.parametrize(
    "data",
    [
        {"action": "tool", "tool": None, "summary": "Missing alias"},
        {"action": "finish", "tool": "send", "summary": "Unwanted alias"},
        {"action": "tool", "tool": "send", "summary": "Execute", "arguments": {"message": "new"}},
        {"action": "finish", "tool": None, "summary": "Bearer ABCDEFGH012345"},
        {"action": "finish", "tool": None, "summary": "AQ." + "A" * 40},
    ],
)
def test_invalid_decision(data):
    with pytest.raises(ValidationError):
        Decision.model_validate(data)


def test_langgraph_resumes_approval_at_gateway_and_bounds_errors():
    calls = []
    state = Checkpoint(
        phase="approval",
        steps=1,
        tokens=5,
        decision=Decision(action="tool", tool="send", summary="Request approval."),
    )

    class Activities:
        async def reason(self, state: State) -> State:
            calls.append("reason")
            return State(checkpoint=None, error=NodeError(code="INVALID_OUTPUT"))

        async def dispatch(self, state: State) -> State:
            calls.append("gateway")
            return state

    assert asyncio.run(resume(Activities(), state))["checkpoint"] == state
    assert calls == ["gateway"]
    result = asyncio.run(resume(Activities(), None))
    assert result["error"] is not None and calls == ["gateway", "reason"]
