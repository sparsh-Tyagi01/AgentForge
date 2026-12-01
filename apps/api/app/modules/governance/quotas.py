"""Database admission counters. Writers hold the existing organization mutex."""

from datetime import datetime
from typing import Literal
from uuid import UUID

from fastapi import HTTPException
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.modules.identity.models import Membership, ServiceAccount
from app.modules.persistence.models import (
    QUOTA_BOUNDS,
    OrganizationQuota,
    TeamInvitation,
    Workflow,
    WorkflowAPIKey,
    WorkflowAsset,
    WorkflowRun,
)

Quota = Literal[
    "max_members",
    "max_workflows",
    "max_active_runs",
    "max_daily_runs",
    "max_api_keys",
    "max_templates",
]
RUN_ACTIVE = ("PENDING", "RUNNING", "WAITING")


def limit(policy: OrganizationQuota | None, quota: Quota) -> int:
    if policy is None:
        return QUOTA_BOUNDS[quota][1]
    return int(getattr(policy, quota))


def usage(db: Session, org: UUID, quota: Quota, at: datetime) -> int:
    if quota == "max_members":
        count = (
            select(func.count()).select_from(Membership).where(Membership.organization_id == org)
        )
    elif quota == "max_workflows":
        count = select(func.count()).select_from(Workflow).where(Workflow.organization_id == org)
    elif quota == "max_templates":
        count = (
            select(func.count())
            .select_from(WorkflowAsset)
            .where(
                WorkflowAsset.organization_id == org,
                WorkflowAsset.kind == "template",
                WorkflowAsset.revoked_at.is_(None),
            )
        )
    elif quota == "max_api_keys":
        legacy = (
            db.scalar(
                select(func.count())
                .select_from(ServiceAccount)
                .where(
                    ServiceAccount.organization_id == org,
                    ServiceAccount.revoked_at.is_(None),
                    ServiceAccount.expires_at > at,
                )
            )
            or 0
        )
        count = (
            select(func.count())
            .select_from(WorkflowAPIKey)
            .where(
                WorkflowAPIKey.organization_id == org,
                WorkflowAPIKey.revoked_at.is_(None),
                WorkflowAPIKey.expires_at > at,
            )
        )
        return legacy + (db.scalar(count) or 0)
    else:
        count = (
            select(func.count())
            .select_from(WorkflowRun)
            .where(WorkflowRun.organization_id == org, WorkflowRun.plan_jsonb.is_not(None))
        )
        if quota == "max_active_runs":
            count = count.where(WorkflowRun.status.in_(RUN_ACTIVE))
        else:
            count = count.where(
                WorkflowRun.created_at
                >= at.replace(
                    hour=0,
                    minute=0,
                    second=0,
                    microsecond=0,
                )
            )
    return db.scalar(count) or 0


def enforce(db: Session, org: UUID, quota: Quota, at: datetime) -> None:
    policy = db.get(OrganizationQuota, org)
    # Unconfigured organizations retain their pre-governance admission behavior.
    if policy is None and quota != "max_active_runs":
        return
    if usage(db, org, quota, at) >= limit(policy, quota):
        raise HTTPException(429)


def pending_invitations(db: Session, org: UUID, at: datetime) -> int:
    return (
        db.scalar(
            select(func.count())
            .select_from(TeamInvitation)
            .where(
                TeamInvitation.organization_id == org,
                TeamInvitation.expires_at > at,
                TeamInvitation.accepted_at.is_(None),
                TeamInvitation.revoked_at.is_(None),
            )
        )
        or 0
    )
