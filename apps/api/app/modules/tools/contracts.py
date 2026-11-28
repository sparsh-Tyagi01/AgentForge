"""Typed tool proposals, policy versions and exact-action decisions."""

from datetime import datetime
from typing import Annotated, Literal
from uuid import UUID

from pydantic import Field, StringConstraints, field_validator

from app.core.contracts import Contract
from app.modules.integrations.actions.contracts import Action
from app.modules.nodes.contracts import JsonObject
from app.modules.workflows.schemas import Identifier
from app.security.egress import HOSTNAME

Decision = Literal["ALLOW", "DENY", "REQUIRE_APPROVAL"]
ApprovalStatus = Literal["REQUESTED", "APPROVED", "REJECTED", "EXPIRED", "REVOKED", "CONSUMED"]
ActionHash = Annotated[str, StringConstraints(pattern=r"^[0-9a-f]{64}$")]
Tool = Literal["http.request.read"] | Action
TOOL_CONTRACT_VERSION = "v1"
JsonUUID = Annotated[UUID, Field(strict=False)]


class ToolProposal(Contract):
    run_id: JsonUUID
    node_id: Identifier
    tool: Tool
    connection_id: JsonUUID | None = None
    arguments: JsonObject
    idempotency_key: Annotated[str, StringConstraints(pattern=r"^[0-9a-f]{32}$")]


class ToolPolicy(Contract):
    schema_version: Literal[1] = 1
    default: Decision = "DENY"
    hosts: dict[str, Decision] = Field(default_factory=dict, max_length=100)
    max_calls_per_run: int = Field(default=256, ge=1, le=256)
    approval_ttl_seconds: int = Field(default=900, ge=1, le=3600)

    @field_validator("hosts")
    @classmethod
    def exact_hosts(cls, hosts: dict[str, Decision]) -> dict[str, Decision]:
        if any(not HOSTNAME.fullmatch(host) for host in hosts):
            raise ValueError("Policies require exact lowercase DNS names")
        return hosts


class PublishToolPolicy(Contract):
    current_version: int = Field(ge=0, le=2147483646)
    policy: ToolPolicy


class PolicyOutput(Contract):
    id: UUID | None
    version: int
    policy: ToolPolicy


class ApprovalResolution(Contract):
    action_hash: ActionHash
    decision: Literal["APPROVE", "REJECT", "REVOKE"]


class ApprovalOutput(Contract):
    id: UUID
    run_id: UUID
    node_run_id: UUID
    policy_version_id: UUID
    initiator_id: UUID
    approver_id: UUID | None
    tool: Tool
    url: str
    action_hash: ActionHash
    status: ApprovalStatus
    expires_at: datetime
    consumed_at: datetime | None
    connection_id: UUID | None = Field(default=None, exclude_if=lambda value: value is None)
    resource: str | None = Field(default=None, exclude_if=lambda value: value is None)
    arguments: JsonObject | None = Field(default=None, exclude_if=lambda value: value is None)


class ApprovalRequired(Contract):
    """Internal durable worker outcome. The node SDK contract stays unchanged."""

    status: Literal["approval_required"] = "approval_required"
