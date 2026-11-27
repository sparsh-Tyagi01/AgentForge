"""Versioned public and model-facing workflow generation contracts."""

from datetime import datetime
from typing import Annotated, Literal
from uuid import UUID

from pydantic import Field, StringConstraints, field_validator

from app.core.contracts import Contract
from app.modules.inference.contracts import ModelId
from app.modules.workflows.lifecycle_schemas import DraftDocument, WorkflowDetail
from app.modules.workflows.schemas import EdgeV1, Identifier, Issue, NodeType, Version, WorkflowV1

MAX_ATTEMPTS = 2
MAX_NODES = 12
MAX_EDGES = 24
Missing = Literal[
    "goal",
    "trigger",
    "input_field",
    "condition",
    "output",
    "labels",
    "external_connection",
    "destination",
    "approval",
]
Assumption = Literal["manual_start", "event_payload_supplies_input", "result_stays_in_run"]
Status = Literal["draft", "needs_input", "failed", "pending"]


class GenerationRequest(Contract):
    prompt: Annotated[str, StringConstraints(strip_whitespace=True, min_length=3, max_length=3000)]
    model: ModelId


class ProposedNode(Contract):
    id: Identifier
    type: NodeType
    version: Version
    config_json: Annotated[str, StringConstraints(min_length=2, max_length=2048)]


class Proposal(Contract):
    schema_version: Literal[1]
    name: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=120)]
    nodes: list[ProposedNode] = Field(max_length=MAX_NODES)
    edges: list[EdgeV1] = Field(max_length=MAX_EDGES)
    missing: list[Missing] = Field(max_length=9)
    assumptions: list[Assumption] = Field(max_length=3)

    @field_validator("schema_version", mode="before")
    @classmethod
    def integer_version(cls, value: object) -> object:
        return WorkflowV1.integer_version(value)


class PermissionsPreview(Contract):
    capabilities: list[str]
    external_effects: list[Literal["sends_workflow_input_to_configured_model"]]
    manual_publish_required: Literal[True] = True


class GenerationProvenance(Contract):
    graph_sha256: Annotated[str, StringConstraints(pattern=r"^[0-9a-f]{64}$")]
    original_draft: DraftDocument


class GenerationResult(Contract):
    id: UUID
    status: Status
    model: ModelId
    prompt_version: Literal[1] = 1
    created_at: datetime
    attempts: int = Field(ge=0, le=MAX_ATTEMPTS)
    missing: list[Missing] = Field(default_factory=list)
    assumptions: list[Assumption] = Field(default_factory=list)
    issues: list[Issue] = Field(default_factory=list)
    permissions: PermissionsPreview | None = None
    provenance: GenerationProvenance | None = None
    workflow: WorkflowDetail | None = None
