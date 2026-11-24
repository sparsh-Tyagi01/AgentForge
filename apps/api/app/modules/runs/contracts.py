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
EXTERNAL_QUEUE = "workflow.external"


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


class ReplayRun(Contract):
    version_id: Annotated[UUID, Field(strict=False)]
    acknowledge_side_effects: bool = False


RecoveryWarning = Literal["REPLAY_MAY_REPEAT_EXTERNAL_CALLS", "EXTERNAL_OUTCOME_UNKNOWN"]
DeadLetterReason = Literal[
    "BROKER_EXHAUSTED", "DELIVERY_EXHAUSTED", "CLAIM_EXHAUSTED", "EXTERNAL_OUTCOME_UNKNOWN"
]
AttemptStatus = Literal["RUNNING", "COMPLETED", "FAILED", "CANCELLED", "TIMED_OUT", "UNKNOWN"]


class ReplayResult(Contract):
    run: RunSummary
    source_run_id: UUID
    warnings: tuple[RecoveryWarning, ...]


class AttemptRecovery(Contract):
    id: UUID
    node_id: str
    attempt_no: int
    status: AttemptStatus
    dispatch_id: UUID | None
    lease_expires_at: datetime
    last_heartbeat_at: datetime | None
    external_outcome_unknown: bool
    error_code: str | None


class DeadLetterSummary(Contract):
    id: UUID
    node_id: str
    reason: DeadLetterReason
    dispatch_id: UUID | None
    attempt_id: UUID | None
    created_at: datetime


class RunRecovery(Contract):
    run_id: UUID
    replayed_from_run_id: UUID | None
    warnings: tuple[RecoveryWarning, ...]
    attempts: tuple[AttemptRecovery, ...]
    dead_letters: tuple[DeadLetterSummary, ...]
