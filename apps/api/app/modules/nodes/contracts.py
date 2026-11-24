from datetime import datetime
from typing import Annotated, Literal, Protocol
from uuid import UUID

from pydantic import AwareDatetime, Field, JsonValue, StringConstraints

from app.core.contracts import Contract
from app.modules.workflows.schemas import Identifier, Outcome

JsonObject = dict[str, JsonValue]
ErrorCode = Literal[
    "UNKNOWN_NODE",
    "INVALID_CONFIG",
    "INVALID_INPUT",
    "INVALID_OUTPUT",
    "UNAUTHORIZED",
    "DEADLINE_EXCEEDED",
    "TIMEOUT",
    "ATTEMPT_LIMIT",
    "NODE_FAILED",
    "INVALID_VALUE",
    "EGRESS_DENIED",
    "HTTP_UNAVAILABLE",
    "HTTP_REJECTED",
    "HTTP_INVALID_RESPONSE",
    "INTERNAL_ERROR",
]


class NodeContext(Contract):
    """Constructed by trusted runtime code after loading tenant-owned run state."""

    run_id: UUID
    node_id: Identifier
    attempt_id: UUID
    organization_id: UUID
    deadline: AwareDatetime
    inputs: JsonObject
    capability_grants: frozenset[str] = frozenset()
    attempt_number: int = Field(default=1, ge=1, le=3)
    resume_at: AwareDatetime | None = None


class NodeError(Contract):
    code: ErrorCode
    retryable: bool = False
    reason_code: Annotated[str, StringConstraints(pattern=r"^[A-Z][A-Z0-9_]{0,63}$")] | None = None


ArtifactRef = Annotated[str, StringConstraints(pattern=r"^artifact://[0-9a-f-]{36}/[0-9a-f-]{36}$")]


class Completed(Contract):
    status: Literal["completed"] = "completed"
    outcome: Outcome = "success"
    outputs: JsonObject
    artifact_refs: tuple[ArtifactRef, ...] = Field(default=(), max_length=32)


class Waiting(Contract):
    status: Literal["waiting"] = "waiting"
    resume_at: AwareDatetime


class Failed(Contract):
    status: Literal["failed"] = "failed"
    error: NodeError
    retry_at: AwareDatetime | None = None


NodeResult = Annotated[Completed | Waiting | Failed, Field(discriminator="status")]


class NodeFault(Exception):
    def __init__(
        self,
        code: ErrorCode,
        *,
        retryable: bool = False,
        reason_code: str | None = None,
        retry_after_seconds: int = 0,
    ) -> None:
        super().__init__(code)
        self.error = NodeError(code=code, retryable=retryable, reason_code=reason_code)
        self.retry_after_seconds = retry_after_seconds


class NodeExecutor(Protocol):
    async def execute(
        self, config: Contract, ctx: NodeContext, now: datetime
    ) -> Completed | Waiting: ...
