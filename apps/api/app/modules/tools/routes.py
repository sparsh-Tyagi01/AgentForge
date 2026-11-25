"""Organization policy publication and review of durable exact-action approvals."""

from uuid import UUID

from fastapi import APIRouter, HTTPException
from pydantic import ValidationError
from sqlalchemy import select

from app.modules.identity.routes import audit
from app.modules.persistence.models import Approval, PolicyVersion
from app.modules.runs.contracts import RUN_DONE
from app.modules.runs.orchestrator import database_now, lock_run
from app.modules.tools.contracts import (
    ApprovalOutput,
    ApprovalResolution,
    PolicyOutput,
    PublishToolPolicy,
)
from app.modules.tools.gateway import APPROVER_ROLES, POLICY_NAME, current_policy
from app.modules.workflows.lifecycle_routes import (
    MUTATION,
    Publisher,
    WorkflowJSONRoute,
    scoped_access,
)
from app.modules.workflows.schemas import MAX_BODY_BYTES
from app.security.identity import DB, Human

router = APIRouter(
    prefix="/organizations/{organization_id}",
    tags=["tool governance"],
    route_class=WorkflowJSONRoute,
    max_body_size=MAX_BODY_BYTES,
)


def load_policy(db: DB, organization_id: UUID) -> PolicyOutput:
    try:
        row, policy = current_policy(db, organization_id)
    except ValidationError:
        raise HTTPException(503) from None
    return PolicyOutput(
        id=row.id if row else None, version=row.version_number if row else 0, policy=policy
    )


@router.get("/tool-policy", operation_id="getToolPolicy")
def get_policy(access: Publisher, db: DB) -> PolicyOutput:
    return load_policy(db, access.organization_id)


@router.post(
    "/tool-policy", status_code=201, dependencies=MUTATION, operation_id="publishToolPolicy"
)
def publish_policy(access: Publisher, db: DB, body: PublishToolPolicy) -> PolicyOutput:
    old = load_policy(db, access.organization_id)
    if old.version != body.current_version:
        raise HTTPException(409)
    row = PolicyVersion(
        organization_id=access.organization_id,
        name=POLICY_NAME,
        version_number=old.version + 1,
        policy_jsonb=body.policy.model_dump(mode="json"),
    )
    db.add(row)
    db.flush()
    audit(
        db,
        access.actor,
        "tool.policy_published",
        row.id,
        row.organization_id,
        {"version": str(row.version_number)},
    )
    return PolicyOutput(id=row.id, version=row.version_number, policy=body.policy)


def render_approval(row: Approval) -> ApprovalOutput:
    return ApprovalOutput.model_validate(
        {
            "id": row.id,
            "run_id": row.run_id,
            "node_run_id": row.node_run_id,
            "policy_version_id": row.policy_version_id,
            "initiator_id": row.initiator_id,
            "approver_id": row.approver_id,
            "tool": row.tool,
            "action_hash": row.action_hash,
            "url": row.arguments_jsonb["url"]
            if row.connection_id is None
            else f"https://{row.target_jsonb['host']}",
            "connection_id": row.connection_id,
            "resource": row.target_jsonb.get("resource"),
            "arguments": row.arguments_jsonb if row.connection_id is not None else None,
            "status": row.status,
            "expires_at": row.expires_at,
            "consumed_at": row.consumed_at,
        }
    )


@router.get("/runs/{run_id}/approvals", operation_id="listToolApprovals")
def list_approvals(
    organization_id: UUID,
    run_id: UUID,
    actor: Human,
    db: DB,
) -> tuple[ApprovalOutput, ...]:
    access = scoped_access(organization_id, actor, db)
    if access.role not in APPROVER_ROLES:
        raise HTTPException(403)
    run = lock_run(db, organization_id, run_id)
    if run is None:
        raise HTTPException(404)
    rows = db.scalars(
        select(Approval)
        .where(
            Approval.organization_id == organization_id,
            Approval.run_id == run.id,
            Approval.initiator_id.is_not(None),
        )
        .order_by(Approval.created_at, Approval.id)
    )
    return tuple(render_approval(row) for row in rows)


@router.post(
    "/runs/{run_id}/approvals/{approval_id}/decision",
    dependencies=MUTATION,
    operation_id="resolveToolApproval",
)
def resolve_approval(
    organization_id: UUID,
    run_id: UUID,
    approval_id: UUID,
    actor: Human,
    db: DB,
    body: ApprovalResolution,
) -> ApprovalOutput:
    access = scoped_access(organization_id, actor, db, lock=True)
    if access.role not in APPROVER_ROLES:
        raise HTTPException(403)
    run = lock_run(db, organization_id, run_id)
    if run is None:
        raise HTTPException(404)
    row = db.scalar(
        select(Approval)
        .where(
            Approval.organization_id == organization_id,
            Approval.run_id == run_id,
            Approval.id == approval_id,
            Approval.initiator_id.is_not(None),
        )
        .with_for_update()
    )
    if row is None:
        raise HTTPException(404)
    if row.initiator_id == actor.id:
        raise HTTPException(403)
    if run.status in RUN_DONE or run.cancel_requested_at is not None:
        raise HTTPException(409)
    if row.action_hash != body.action_hash:
        raise HTTPException(409)
    at = database_now(db)
    if row.expires_at <= at:
        # The orchestrator owns expiration and will observe this at its next tick.
        raise HTTPException(409)
    if body.decision == "APPROVE":
        if load_policy(db, organization_id).id != row.policy_version_id:
            raise HTTPException(409)
        if row.status == "APPROVED" and row.approver_id == actor.id:
            return render_approval(row)
        if row.status != "REQUESTED":
            raise HTTPException(409)
        row.status, row.approver_id = "APPROVED", actor.id
    elif body.decision == "REJECT" and row.status == "REQUESTED":
        row.status, row.approver_id = "REJECTED", actor.id
    elif body.decision == "REVOKE" and row.status in {"REQUESTED", "APPROVED"}:
        row.status = "REVOKED"
    else:
        raise HTTPException(409)
    run.next_tick_at = at
    audit(
        db,
        actor,
        "tool.approval_resolved",
        row.id,
        organization_id,
        {"decision": body.decision, "action_hash": row.action_hash},
    )
    return render_approval(row)
