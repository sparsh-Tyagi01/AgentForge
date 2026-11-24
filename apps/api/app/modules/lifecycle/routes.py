from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import select

from app.modules.identity.models import Organization
from app.modules.identity.routes import audit
from app.modules.lifecycle.schemas import RetentionInput, RetentionOutput, RetentionPreview
from app.modules.lifecycle.service import policy_output, preview, tenant_context
from app.modules.persistence.models import RetentionPolicy
from app.security.identity import DB, Human, authorize, csrf, now

router = APIRouter(tags=["data-lifecycle"])


@router.get(
    "/organizations/{organization_id}/retention-policy",
    response_model=RetentionOutput,
    operation_id="getRetentionPolicy",
)
def get_policy(organization_id: UUID, actor: Human, db: DB) -> RetentionOutput:
    authorize(db, actor, organization_id, "organization:read")
    tenant_context(db, organization_id)
    return policy_output(db.get(RetentionPolicy, organization_id))


@router.put(
    "/organizations/{organization_id}/retention-policy",
    response_model=RetentionOutput,
    dependencies=[Depends(csrf)],
    operation_id="setRetentionPolicy",
)
def put_policy(
    organization_id: UUID, body: RetentionInput, actor: Human, db: DB
) -> RetentionOutput:
    role = authorize(db, actor, organization_id, "organization:read", lock=True)
    if role != "owner":
        raise HTTPException(403)
    tenant_context(db, organization_id)
    policy = db.get(RetentionPolicy, organization_id)
    if body.expected_version != (policy.version if policy else 0):
        raise HTTPException(409)
    values = body.model_dump(exclude={"expected_version"})
    if policy is None:
        policy = RetentionPolicy(
            organization_id=organization_id, updated_by=actor.id, version=1, **values
        )
        db.add(policy)
    else:
        for name, value in values.items():
            setattr(policy, name, value)
        policy.version += 1
        policy.updated_by = actor.id
        policy.updated_at = now()
    audit(
        db,
        actor,
        "data.retention_policy_updated",
        organization_id,
        organization_id,
        {
            "version": str(policy.version),
            "enabled": str(body.enabled),
            "legal_hold": str(body.legal_hold),
            "run_days": str(body.run_days),
            "evaluation_days": str(body.evaluation_days),
            "usage_days": str(body.usage_days),
            "audit_days": str(body.audit_days),
            "outbox_days": str(body.outbox_days),
        },
    )
    db.flush()
    return policy_output(policy)


@router.get(
    "/organizations/{organization_id}/retention-preview",
    response_model=RetentionPreview,
    operation_id="previewRetention",
)
def get_preview(
    organization_id: UUID,
    actor: Human,
    db: DB,
    batch_size: Annotated[int, Query(ge=1, le=1000)] = 100,
) -> RetentionPreview:
    role = authorize(db, actor, organization_id, "organization:read")
    if role not in {"owner", "admin"}:
        raise HTTPException(403)
    # Same lock order as execution; legal-hold/policy reads are consistent within the preview.
    db.scalar(select(Organization).where(Organization.id == organization_id).with_for_update())
    tenant_context(db, organization_id)
    return preview(db, organization_id, batch_size)
