"""Versioned, bounded agent configuration and durable state."""

from typing import Annotated, Literal
from uuid import UUID

from pydantic import Field, StringConstraints, field_validator, model_validator

from app.core.contracts import Contract
from app.modules.inference.contracts import ModelId
from app.modules.integrations.actions.contracts import SPECS, Action
from app.modules.nodes.contracts import JsonObject
from app.modules.persistence.validation import validate_credential_free
from app.modules.tools.contracts import ActionHash
from app.modules.workflows.schemas import Identifier, WorkflowV1

AGENT_CAPABILITY = "agent.reason"
AGENT_NODE = "ai.agent"
MAX_TOOL_CHOICES = 4
MODEL_SECONDS = 8
TOOL_SECONDS = 12
AGENT_SECONDS = 23

ConnectionId = Annotated[
    str, StringConstraints(pattern=r"^[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}$")
]
Phase = Literal["model_pending", "decided", "approval", "dispatched", "done"]
Summary = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=1200)]


class AgentTool(Contract):
    action: Action
    connection_id: ConnectionId
    arguments: JsonObject

    @model_validator(mode="after")
    def valid_action(self) -> "AgentTool":
        validate_credential_free(self.arguments)
        SPECS[self.action].arguments.model_validate(self.arguments)
        return self


class AgentConfig(Contract):
    model: ModelId
    tools: dict[Identifier, AgentTool] = Field(default_factory=dict, max_length=MAX_TOOL_CHOICES)
    knowledge_documents: list[ConnectionId] = Field(default_factory=list, max_length=8)

    @model_validator(mode="after")
    def separate_knowledge_and_tools(self) -> "AgentConfig":
        if self.knowledge_documents and self.tools:
            raise ValueError("Grounded agents cannot dispatch tools")
        if len(set(self.knowledge_documents)) != len(self.knowledge_documents):
            raise ValueError("Duplicate knowledge documents")
        return self


class Decision(Contract):
    action: Literal["finish", "tool"]
    tool: Identifier | None
    summary: Summary

    @model_validator(mode="after")
    def valid_decision(self) -> "Decision":
        if (self.action == "tool") != (self.tool is not None):
            raise ValueError("Action does not match selected tool")
        validate_credential_free(self.summary)
        return self


class GroundedDecision(Decision):
    citations: list[Annotated[str, StringConstraints(pattern=r"^K[1-3]$")]] = Field(max_length=3)


class ToolEvidence(Contract):
    action: Action
    result_sha256: ActionHash
    attempt_id: Annotated[UUID, Field(strict=False)]


class Checkpoint(Contract):
    schema_version: Literal[1] = 1
    phase: Phase
    decision: Decision | None = None
    evidence: ToolEvidence | None = None
    grounded: bool = False
    tokens: int = Field(default=0, ge=0, le=10_000_000)
    steps: int = Field(default=0, ge=0, le=2)

    @field_validator("schema_version", mode="before")
    @classmethod
    def integer_version(cls, value: object) -> object:
        return WorkflowV1.integer_version(value)

    @model_validator(mode="after")
    def consistent_phase(self) -> "Checkpoint":
        if (self.phase == "model_pending") != (self.decision is None):
            raise ValueError("Checkpoint decision is inconsistent")
        if self.phase in {"approval", "dispatched"} and (
            self.decision is None or self.decision.action != "tool"
        ):
            raise ValueError("Tool checkpoint requires a tool decision")
        has_tool_result = (
            self.phase == "done" and self.decision is not None and self.decision.action == "tool"
        )
        expected_steps = 2 if has_tool_result else int(self.phase != "model_pending")
        if (
            self.steps != expected_steps
            or (self.evidence is not None) != has_tool_result
            or (self.phase == "model_pending" and self.tokens != 0)
        ):
            raise ValueError("Checkpoint step and result are inconsistent")
        return self


class AgentOutput(Contract):
    summary: Summary
    steps: int = Field(ge=1, le=2)
    tokens: int = Field(ge=0, le=10_000_000)
    tool: ToolEvidence | None
    knowledge_answer_ready: bool = Field(default=False, exclude_if=lambda value: not value)
