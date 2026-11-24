from datetime import datetime
from typing import Literal
from uuid import UUID

from app.core.contracts import Contract
from app.modules.nodes.contracts import ErrorCode
from app.modules.runs.contracts import AttemptStatus, NodeStatus, RunStatus

ArtifactKind = Literal["input", "output"]
EventKind = Literal["run.status", "run.cancel_requested", "node.status", "attempt.status"]
StreamErrorCode = Literal["ACCESS_REVOKED", "RUN_UNAVAILABLE", "TEMPORARILY_UNAVAILABLE"]


class ExecutionError(Contract):
    code: ErrorCode


class TimelineEvent(Contract):
    id: str
    run_id: UUID
    workflow_version_id: UUID
    correlation_id: UUID
    timestamp: datetime
    kind: EventKind
    status: RunStatus | NodeStatus | AttemptStatus | Literal["REQUESTED"]
    level: Literal["info", "warning", "error"]
    node_run_id: UUID | None
    attempt_id: UUID | None
    artifact_id: UUID | None
    error: ExecutionError | None


class TimelinePage(Contract):
    run_id: UUID
    correlation_id: UUID
    events: tuple[TimelineEvent, ...]
    next_cursor: str | None
    has_more: bool
    terminal: bool


class DebugArtifact(Contract):
    id: UUID
    run_id: UUID
    correlation_id: UUID
    node_run_id: UUID
    attempt_id: UUID
    kind: ArtifactKind
    field_count: int
    size_bucket: Literal["small", "medium", "large"]
    redacted: Literal[True] = True


class StreamError(Contract):
    code: StreamErrorCode
