from datetime import datetime
from typing import Annotated, Literal
from uuid import UUID

from pydantic import Field

from app.core.contracts import Contract
from app.modules.persistence.models import JsonObject

RunStatus = Literal[
    "PENDING", "RUNNING", "WAITING", "COMPLETED", "FAILED", "CANCELLED", "TIMED_OUT"
]
NodeStatus = Literal[
    "PENDING",
    "READY",
    "QUEUED",
    "RUNNING",
    "WAITING",
    "WAITING_APPROVAL",
    "COMPLETED",
    "FAILED",
    "SKIPPED",
    "CANCELLED",
]
RUN_DONE = frozenset({"COMPLETED", "FAILED", "CANCELLED", "TIMED_OUT"})
NODE_DONE = frozenset({"COMPLETED", "FAILED", "SKIPPED", "CANCELLED"})
EVENT_TYPE = "orchestrator.node.execute.v1"
TASK_NAME = "agentforge.workflow.execute_node"
WORKFLOW_QUEUE = "workflow"


class StartRun(Contract):
    version_id: Annotated[UUID, Field(strict=False)] | None = None
    event: JsonObject = Field(default_factory=dict)


class Delivery(Contract):
    organization_id: UUID
    run_id: UUID
    node_run_id: UUID
    dispatch_id: UUID


class RunSummary(Contract):
    id: UUID
    workflow_id: UUID
    workflow_version_id: UUID
    status: RunStatus
    started_at: datetime | None
    ended_at: datetime | None
    deadline_at: datetime | None
    cancel_requested_at: datetime | None


class NodeSnapshot(Contract):
    node_id: str
    status: NodeStatus
    attempt_id: UUID | None
    outputs: JsonObject


class RunDetail(RunSummary):
    nodes: tuple[NodeSnapshot, ...]
