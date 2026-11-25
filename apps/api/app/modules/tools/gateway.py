"""Authorize the exact action before arming a single outbound call."""

import json
from dataclasses import dataclass
from datetime import datetime, timedelta
from hmac import compare_digest
from uuid import UUID

from pydantic import JsonValue, ValidationError
from sqlalchemy import func, select, text
from sqlalchemy.orm import Session

from app.core.config import Settings
from app.modules.identity.models import Membership, User
from app.modules.identity.routes import audit
from app.modules.nodes.contracts import NodeError, NodeFault
from app.modules.persistence.models import (
    Approval,
    JsonObject,
    NodeAttempt,
    NodeRun,
    PolicyVersion,
    WorkflowRun,
    WorkflowVersion,
)
from app.modules.persistence.validation import validate_credential_free
from app.modules.runs.contracts import RUN_DONE
from app.modules.tools.contracts import ApprovalRequired, ToolPolicy, ToolProposal
from app.modules.workflows.registry import REGISTRY, HttpConfig
from app.modules.workflows.schemas import WorkflowV1
from app.security.egress import HTTP_READ, HttpAction, host_allowed, https_target
from app.security.identity import Principal

POLICY_NAME = "agentforge.tool-gateway.v1"
ADMIN_ROLES = {"owner", "admin"}
APPROVER_ROLES = ADMIN_ROLES | {"approver"}


def role_for(db: Session, organization_id: UUID, user_id: UUID | None) -> str | None:
    return db.scalar(
        select(Membership.role)
        .join(User, User.id == Membership.user_id)
        .where(
            Membership.organization_id == organization_id,
            Membership.user_id == user_id,
            User.active.is_(True),
        )
    )


def current_policy(db: Session, org: UUID) -> tuple[PolicyVersion | None, ToolPolicy]:
    row = db.scalar(
        select(PolicyVersion)
        .where(PolicyVersion.organization_id == org, PolicyVersion.name == POLICY_NAME)
        .order_by(PolicyVersion.version_number.desc())
        .limit(1)
    )
    return row, ToolPolicy.model_validate(row.policy_jsonb) if row else ToolPolicy(default="ALLOW")


def managed_approval(db: Session, node: NodeRun) -> Approval | None:
    return db.scalar(
        select(Approval).where(
            Approval.organization_id == node.organization_id,
            Approval.run_id == node.run_id,
            Approval.node_run_id == node.id,
            Approval.initiator_id.is_not(None),
        )
    )


def canonical_hash(
    db: Session,
    node: NodeRun,
    policy_id: UUID | None,
    arguments: JsonObject,
    target: JsonObject,
) -> str:
    return str(
        db.execute(
            text("""SELECT agentforge_tool_action_hash(
            :org, :run, :node, NULL, :policy, :tool,
            CAST(:target AS jsonb), CAST(:arguments AS jsonb)
        )"""),
            {
                "org": node.organization_id,
                "run": node.run_id,
                "node": node.id,
                "policy": policy_id,
                "tool": HTTP_READ,
                "target": json.dumps(target, allow_nan=False),
                "arguments": json.dumps(arguments, allow_nan=False),
            },
        ).scalar_one()
    )


@dataclass(frozen=True, slots=True)
class HttpPermit:
    organization_id: UUID
    url: str


@dataclass(slots=True)
class AuthorizedHttpAction:
    """Single-use, exact-target wrapper. Only the worker supplies the outbound adapter."""

    permit: HttpPermit
    outbound: HttpAction
    used: bool = False

    async def get_json(self, organization_id: UUID, url: str) -> JsonValue:
        if self.used or (organization_id, url) != (self.permit.organization_id, self.permit.url):
            raise NodeFault("UNAUTHORIZED")
        self.used = True
        return await self.outbound.get_json(organization_id, url)


def audit_tool(
    db: Session,
    run: WorkflowRun,
    attempt: NodeAttempt,
    decision: str,
    *,
    policy_id: UUID | None = None,
    approval: Approval | None = None,
    reason: str | None = None,
    action_hash: str | None = None,
) -> None:
    if run.requested_by is not None:
        audit(
            db,
            Principal("user", run.requested_by),
            "tool.decision",
            attempt.id,
            run.organization_id,
            {
                "tool": HTTP_READ,
                "decision": decision,
                "reason": reason,
                "run_id": str(run.id),
                "correlation_id": str(run.correlation_id or run.id),
                "workflow_version_id": str(run.workflow_version_id),
                "policy_version_id": str(policy_id) if policy_id else None,
                "approval_id": str(approval.id) if approval else None,
                "action_hash": action_hash,
            },
        )


def authorize_tool(
    db: Session,
    settings: Settings,
    run: WorkflowRun,
    node: NodeRun,
    attempt: NodeAttempt,
    version: WorkflowVersion,
    proposal: object,
    at: datetime,
) -> HttpPermit | ApprovalRequired | NodeError:
    """The caller owns the organization and run locks through commit before outbound I/O."""
    policy_id = None
    approval = None
    digest = None

    def deny(reason: str, *, egress: bool = False) -> NodeError:
        audit_tool(
            db,
            run,
            attempt,
            "DENY",
            policy_id=policy_id,
            approval=approval,
            reason=reason,
            action_hash=digest,
        )
        return NodeError(code="EGRESS_DENIED" if egress else "UNAUTHORIZED", reason_code=reason)

    try:
        action = ToolProposal.model_validate(proposal)
        validate_credential_free(action.arguments.model_dump(mode="json"))
        graph = WorkflowV1.model_validate(version.graph_jsonb)
        spec = next(item for item in graph.nodes if item.id == node.node_id)
    except (ValidationError, ValueError, RecursionError, StopIteration):
        return deny("INVALID_TOOL_REQUEST")
    manifest = REGISTRY.get((spec.type, spec.version))
    if (
        run.status in RUN_DONE
        or run.cancel_requested_at is not None
        or run.deadline_at is None
        or at >= run.deadline_at
        or run.requested_by is None
        or role_for(db, run.organization_id, run.requested_by) not in ADMIN_ROLES
        or (node.organization_id, node.run_id) != (run.organization_id, run.id)
        or (attempt.organization_id, attempt.run_id, attempt.node_run_id)
        != (run.organization_id, run.id, node.id)
        or (version.organization_id, version.workflow_id, version.id)
        != (run.organization_id, run.workflow_id, run.workflow_version_id)
        or node.current_attempt_id != attempt.id
        or attempt.dispatch_id is None
        or attempt.dispatch_id != node.dispatch_id
        or node.status != "RUNNING"
        or attempt.status != "RUNNING"
        or attempt.external_started_at is not None
        or attempt.result_jsonb is not None
        or attempt.lease_expires_at <= at
        or action.run_id != run.id
        or action.node_id != node.node_id
        or action.idempotency_key != attempt.id.hex
        or manifest is None
        or manifest.capability != action.tool
    ):
        return deny("TOOL_CONTEXT_DENIED")
    try:
        pinned = HttpConfig.model_validate(
            {key: value for key, value in spec.config.items() if key != "input"}
        )
    except ValidationError:
        return deny("INVALID_TOOL_REQUEST")
    if action.arguments != pinned:
        return deny("TOOL_ARGUMENTS_CHANGED")
    if not host_allowed(settings.http_egress_hosts, run.organization_id, pinned.url):
        return deny("TOOL_EGRESS_DENIED", egress=True)
    try:
        policy_row, policy = current_policy(db, run.organization_id)
    except ValidationError:
        return deny("TOOL_POLICY_UNAVAILABLE")
    policy_id = policy_row.id if policy_row else None
    host = https_target(pinned.url).hostname
    assert host is not None
    decision = policy.hosts.get(host, policy.default)
    approval = managed_approval(db, node)
    arguments: JsonObject = {"url": pinned.url}
    target: JsonObject = {
        "host": host,
        "workflow_version_id": str(version.id),
        "initiator_id": str(run.requested_by),
    }
    digest = canonical_hash(db, node, policy_id, arguments, target)
    if decision == "DENY":
        return deny("TOOL_POLICY_DENIED")
    used = db.scalar(
        select(func.count())
        .select_from(NodeAttempt)
        .where(
            NodeAttempt.organization_id == run.organization_id,
            NodeAttempt.run_id == run.id,
            NodeAttempt.external_started_at.is_not(None),
        )
    )
    if used is not None and used >= policy.max_calls_per_run:
        return deny("TOOL_QUOTA_EXCEEDED")

    if decision == "REQUIRE_APPROVAL" or approval is not None:
        if policy_id is None or decision != "REQUIRE_APPROVAL":
            return deny("APPROVAL_POLICY_CHANGED")
        if approval is None:
            approval = Approval(
                organization_id=run.organization_id,
                run_id=run.id,
                node_run_id=node.id,
                initiator_id=run.requested_by,
                policy_version_id=policy_id,
                tool=HTTP_READ,
                target_jsonb=target,
                arguments_jsonb=arguments,
                action_hash=digest,
                created_at=at,
                expires_at=min(
                    run.deadline_at, at + timedelta(seconds=policy.approval_ttl_seconds)
                ),
            )
            db.add(approval)
            db.flush()
        if (
            not compare_digest(approval.action_hash, digest)
            or approval.initiator_id != run.requested_by
            or approval.expires_at <= at
        ):
            return deny("APPROVAL_INVALID")
        if approval.status == "REQUESTED":
            audit_tool(
                db,
                run,
                attempt,
                "REQUIRE_APPROVAL",
                policy_id=policy_id,
                approval=approval,
                action_hash=digest,
            )
            return ApprovalRequired()
        if (
            approval.status != "APPROVED"
            or approval.approver_id == run.requested_by
            or role_for(db, run.organization_id, approval.approver_id) not in APPROVER_ROLES
        ):
            return deny("APPROVAL_INVALID")
        approval.status, approval.consumed_at = "CONSUMED", at
    # With the run lock held, this marker fences duplicate/ambiguous deliveries. It commits
    # alongside approval consumption before the worker can issue a single request.
    attempt.external_started_at = at
    audit_tool(
        db,
        run,
        attempt,
        "ALLOW",
        policy_id=policy_id,
        approval=approval,
        action_hash=digest,
    )
    return HttpPermit(run.organization_id, pinned.url)
