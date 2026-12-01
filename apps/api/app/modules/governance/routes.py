from datetime import UTC
from typing import cast
from uuid import UUID

from fastapi import APIRouter, HTTPException
from sqlalchemy import and_, select

from app.core.contracts import ErrorResponse
from app.modules.governance import assets, billing, team
from app.modules.governance.contracts import (
    MAX_BODY,
    InboxItem,
    QuotaStatus,
    QuotaUpdate,
    QuotaValues,
)
from app.modules.governance.quotas import RUN_ACTIVE, pending_invitations, usage
from app.modules.identity.routes import audit
from app.modules.persistence.models import Approval, OrganizationQuota, WorkflowRun
from app.modules.runs.orchestrator import database_now
from app.modules.tools.gateway import APPROVER_ROLES, current_policy
from app.modules.tools.routes import render_approval
from app.modules.workflows.lifecycle_routes import LIMIT, MUTATION, OFFSET, Publisher, Reader
from app.security.identity import DB

router = APIRouter(
    tags=["governance"], max_body_size=MAX_BODY, responses={429: {"model": ErrorResponse}}
)
router.include_router(assets.router)
router.include_router(team.router)
router.include_router(billing.router)


def quota_status(db: DB, org: UUID, policy: OrganizationQuota | None) -> QuotaStatus:
    at = database_now(db).astimezone(UTC)
    return QuotaStatus(
        revision=policy.revision if policy else 0,
        configured=policy is not None,
        limits=QuotaValues.model_validate(policy, from_attributes=True)
        if policy
        else QuotaValues(),
        members=usage(db, org, "max_members", at),
        workflows=usage(db, org, "max_workflows", at),
        active_runs=usage(db, org, "max_active_runs", at),
        daily_runs=usage(db, org, "max_daily_runs", at),
        active_api_keys=usage(db, org, "max_api_keys", at),
        templates=usage(db, org, "max_templates", at),
        pending_invitations=pending_invitations(db, org, at),
    )


@router.get("/organizations/{organization_id}/quotas", operation_id="getOrganizationQuotas")
def quotas(access: Reader, db: DB) -> QuotaStatus:
    if access.role not in {"owner", "admin"}:
        raise HTTPException(403)
    return quota_status(
        db, access.organization_id, db.get(OrganizationQuota, access.organization_id)
    )


@router.put(
    "/organizations/{organization_id}/quotas",
    dependencies=MUTATION,
    operation_id="setOrganizationQuotas",
)
def set_quotas(body: QuotaUpdate, access: Publisher, db: DB) -> QuotaStatus:
    if access.role != "owner":
        raise HTTPException(403)
    org = access.organization_id
    row = db.get(OrganizationQuota, org)
    revision = row.revision if row else 0
    if revision != body.expected_revision:
        raise HTTPException(409)
    values = cast(dict[str, int], body.limits.model_dump())
    if row is None:
        row = OrganizationQuota(organization_id=org, revision=1, **values)
        db.add(row)
    else:
        row.revision += 1
        for field, value in values.items():
            setattr(row, field, value)
    db.flush()
    audit(
        db,
        access.actor,
        "organization.quotas_updated",
        org,
        org,
        {"revision": str(row.revision), **{name: str(value) for name, value in values.items()}},
    )
    return quota_status(db, org, row)


@router.get("/organizations/{organization_id}/approval-inbox", operation_id="listApprovalInbox")
def inbox(access: Reader, db: DB, limit: LIMIT = 50, offset: OFFSET = 0) -> tuple[InboxItem, ...]:
    if access.role not in APPROVER_ROLES:
        raise HTTPException(403)
    policy, _ = current_policy(db, access.organization_id)
    if policy is None:
        return ()
    rows = db.execute(
        select(Approval, WorkflowRun.workflow_id)
        .join(
            WorkflowRun,
            and_(
                WorkflowRun.organization_id == Approval.organization_id,
                WorkflowRun.id == Approval.run_id,
            ),
        )
        .where(
            Approval.organization_id == access.organization_id,
            Approval.status == "REQUESTED",
            Approval.expires_at > database_now(db),
            Approval.initiator_id != access.actor.id,
            Approval.policy_version_id == policy.id,
            WorkflowRun.status.in_(RUN_ACTIVE),
            WorkflowRun.cancel_requested_at.is_(None),
        )
        .order_by(Approval.expires_at, Approval.id)
        .limit(limit)
        .offset(offset)
    )
    return tuple(
        InboxItem(workflow_id=workflow_id, approval=render_approval(approval))
        for approval, workflow_id in rows
    )
