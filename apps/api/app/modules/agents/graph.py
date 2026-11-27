"""LangGraph approval interrupts backed by explicitly persisted workflow checkpoints."""

from typing import Protocol, TypedDict, cast

from langchain_core.runnables import RunnableConfig
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.checkpoint.serde.jsonplus import JsonPlusSerializer
from langgraph.graph import END, START, StateGraph
from langgraph.types import Command, interrupt
from langsmith import tracing_context

from app.modules.agents.contracts import Checkpoint
from app.modules.nodes.contracts import JsonObject, NodeError


class State(TypedDict):
    checkpoint: Checkpoint | None
    error: NodeError | None


class GraphState(TypedDict):
    checkpoint: JsonObject | None
    error: JsonObject | None


class Activities(Protocol):
    async def reason(self, state: State) -> State: ...
    async def dispatch(self, state: State) -> State: ...


def unpack(state: GraphState) -> State:
    checkpoint, error = state["checkpoint"], state["error"]
    return State(
        checkpoint=Checkpoint.model_validate(checkpoint) if checkpoint is not None else None,
        error=NodeError.model_validate(error) if error is not None else None,
    )


def pack(state: State) -> GraphState:
    checkpoint, error = state["checkpoint"], state["error"]
    return GraphState(
        checkpoint=cast(JsonObject, checkpoint.model_dump(mode="json")) if checkpoint else None,
        error=cast(JsonObject, error.model_dump(mode="json")) if error else None,
    )


async def resume(activities: Activities, checkpoint: Checkpoint | None) -> State:
    async def reason(state: GraphState) -> GraphState:
        return pack(await activities.reason(unpack(state)))

    async def dispatch(state: GraphState) -> GraphState:
        return pack(await activities.dispatch(unpack(state)))

    def approval_boundary(state: GraphState) -> GraphState:
        # The approval decision itself stays in PostgreSQL. This signal resumes
        # graph control flow; the gateway revalidates the durable approval.
        interrupt("tool_approval")
        return state

    def entry(state: GraphState) -> str:
        current = state["checkpoint"]
        if current is None:
            return "reason"
        return "approval_boundary" if current["phase"] == "approval" else "dispatch"

    def after_dispatch(state: GraphState) -> str:
        current = state["checkpoint"]
        return "approval_boundary" if current and current["phase"] == "approval" else END

    graph = StateGraph(GraphState)
    graph.add_node("reason", reason)
    graph.add_node("dispatch", dispatch)
    graph.add_node("approval_boundary", approval_boundary)
    graph.add_conditional_edges(
        START,
        entry,
        {"reason": "reason", "dispatch": "dispatch", "approval_boundary": "approval_boundary"},
    )
    graph.add_conditional_edges(
        "reason",
        lambda state: "dispatch" if state["error"] is None else END,
        {"dispatch": "dispatch", END: END},
    )
    graph.add_conditional_edges(
        "dispatch", after_dispatch, {"approval_boundary": "approval_boundary", END: END}
    )
    graph.add_edge("approval_boundary", "dispatch")
    # Rebuild the transient graph cursor from the durable, fenced checkpoint.
    # The invocation-local saver contains only JSON primitives and never crosses attempts.
    serde = JsonPlusSerializer(
        pickle_fallback=False,
        allowed_json_modules=(),
        allowed_msgpack_modules=(("langgraph.types", "Interrupt"),),
    )
    workflow = graph.compile(checkpointer=InMemorySaver(serde=serde))
    config: RunnableConfig = {"recursion_limit": 8, "configurable": {"thread_id": "invocation"}}
    with tracing_context(enabled=False):
        result = await workflow.ainvoke(pack(State(checkpoint=checkpoint, error=None)), config)
        if checkpoint is not None and checkpoint.phase == "approval":
            if not result.get("__interrupt__"):
                raise ValueError("Expected an approval boundary")
            result = await workflow.ainvoke(Command(resume=True), config)
    return unpack(GraphState(checkpoint=result["checkpoint"], error=result["error"]))
