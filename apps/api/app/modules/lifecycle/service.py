"""Opt-in bounded relational retention. No object-store deletion is simulated."""

from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

from sqlalchemy import delete, exists, select, text, update
from sqlalchemy.orm import Session

from app.modules.identity.models import IdentityAudit, Organization
from app.modules.lifecycle.schemas import RetentionCounts, RetentionOutput, RetentionPreview
from app.modules.persistence.models import (
    Approval,
    EvaluationRun,
    IdempotencyRecord,
    NodeRun,
    OutboxEvent,
    RetentionPolicy,
    TeamInvitation,
    TriggerEvent,
    UsageEvent,
    WorkflowAPIKey,
    WorkflowAsset,
    WorkflowRun,
)

COLLABORATION_TABLES: dict[str, type[TeamInvitation | WorkflowAsset | WorkflowAPIKey]] = {
    "collaboration_invitations": TeamInvitation,
    "collaboration_assets": WorkflowAsset,
    "collaboration_keys": WorkflowAPIKey,
}


def tenant_context(db: Session, organization_id: UUID) -> None:
    # Unauthenticated ingress may use this for a scoped lookup before signature verification.
    db.execute(
        text("SELECT set_config('agentforge.organization_id', :tenant, true)"),
        {"tenant": str(organization_id)},
    )


def policy_output(policy: RetentionPolicy | None) -> RetentionOutput:
    if policy is None:
        return RetentionOutput(version=0)
    return RetentionOutput.model_validate(
        {field: getattr(policy, field) for field in RetentionOutput.model_fields}
    )


def selections(
    db: Session,
    organization_id: UUID,
    policy: RetentionOutput,
    at: datetime,
    batch_size: int,
    *,
    lock: bool = False,
) -> dict[str, list[UUID]]:
    def cut(days: int) -> datetime:
        return at - timedelta(days=days)

    active_approval = exists().where(
        Approval.organization_id == organization_id,
        Approval.run_id == WorkflowRun.id,
        Approval.status.in_(["REQUESTED", "APPROVED"]),
    )
    pending_run_event = exists().where(
        OutboxEvent.organization_id == organization_id,
        OutboxEvent.run_id == WorkflowRun.id,
        OutboxEvent.published_at.is_(None),
    )
    external_output = exists().where(
        NodeRun.organization_id == organization_id,
        NodeRun.run_id == WorkflowRun.id,
        NodeRun.output_ref.is_not(None),
    )
    eligible_run = select(WorkflowRun.id).where(
        WorkflowRun.organization_id == organization_id,
        WorkflowRun.status.in_(["COMPLETED", "FAILED", "CANCELLED", "TIMED_OUT"]),
        WorkflowRun.ended_at < cut(policy.run_days),
        ~active_approval,
        ~pending_run_event,
    )
    pending_eval_event = exists().where(
        OutboxEvent.organization_id == organization_id,
        OutboxEvent.evaluation_run_id == EvaluationRun.id,
        OutboxEvent.published_at.is_(None),
    )
    queries = {
        "runs": eligible_run.where(WorkflowRun.output_ref.is_(None), ~external_output).order_by(
            WorkflowRun.ended_at, WorkflowRun.id
        ),
        "blocked_external_artifacts": eligible_run.where(
            WorkflowRun.output_ref.is_not(None) | external_output
        ).order_by(WorkflowRun.ended_at, WorkflowRun.id),
        "evaluation_runs": select(EvaluationRun.id)
        .where(
            EvaluationRun.organization_id == organization_id,
            EvaluationRun.status.in_(["COMPLETED", "FAILED", "CANCELLED"]),
            EvaluationRun.ended_at < cut(policy.evaluation_days),
            ~pending_eval_event,
        )
        .order_by(EvaluationRun.ended_at, EvaluationRun.id),
        "usage_events": select(UsageEvent.id)
        .where(
            UsageEvent.organization_id == organization_id,
            UsageEvent.created_at < cut(policy.usage_days),
        )
        .order_by(UsageEvent.created_at, UsageEvent.id),
        "published_outbox": select(OutboxEvent.id)
        .where(
            OutboxEvent.organization_id == organization_id,
            OutboxEvent.published_at < cut(policy.outbox_days),
        )
        .order_by(OutboxEvent.published_at, OutboxEvent.id),
        "expired_idempotency": select(IdempotencyRecord.id)
        .where(
            IdempotencyRecord.organization_id == organization_id,
            IdempotencyRecord.expires_at < at,
            ~exists().where(
                WorkflowRun.organization_id == organization_id,
                WorkflowRun.id == IdempotencyRecord.run_id,
                WorkflowRun.status.not_in(["COMPLETED", "FAILED", "CANCELLED", "TIMED_OUT"]),
            ),
        )
        .order_by(IdempotencyRecord.expires_at, IdempotencyRecord.id),
        "audit_events": select(IdentityAudit.id)
        .where(
            IdentityAudit.organization_id == organization_id,
            IdentityAudit.created_at < cut(policy.audit_days),
        )
        .order_by(IdentityAudit.created_at, IdentityAudit.id),
    }
    for name, record in COLLABORATION_TABLES.items():
        cutoff = cut(policy.audit_days)
        queries[name] = (
            select(record.id)
            .where(
                record.organization_id == organization_id,
                (record.revoked_at < cutoff) | (record.expires_at < cutoff),
            )
            .order_by(record.created_at, record.id)
        )
    result = {}
    for name, query in queries.items():
        if lock and name != "blocked_external_artifacts":
            query = query.with_for_update(skip_locked=True)
        result[name] = list(db.scalars(query.limit(batch_size)))
    return result


def preview(
    db: Session, organization_id: UUID, batch_size: int = 100, *, at: datetime | None = None
) -> RetentionPreview:
    if not 1 <= batch_size <= 1000:
        raise ValueError("Batch size must be between 1 and 1000")
    at = at or datetime.now(UTC)
    policy = policy_output(db.get(RetentionPolicy, organization_id))
    counts = RetentionCounts()
    if policy.enabled and not policy.legal_hold:
        counts = RetentionCounts.model_validate(
            {
                name: len(ids)
                for name, ids in selections(db, organization_id, policy, at, batch_size).items()
            }
        )
    return RetentionPreview(
        policy_version=policy.version,
        enabled=policy.enabled,
        legal_hold=policy.legal_hold,
        batch_size=batch_size,
        calculated_at=at,
        eligible_up_to_batch=counts,
    )


def maintenance_actor(db: Session) -> tuple[str, str]:
    actor = db.execute(text("SELECT current_user, session_user")).one()
    allowed = db.scalar(
        text(
            "SELECT pg_has_role(current_user,c.relowner,'USAGE') OR "
            "(SELECT rolsuper FROM pg_roles WHERE rolname=current_user) FROM pg_class c "
            "WHERE c.oid='identity_audit_logs'::regclass"
        )
    )
    if not allowed:
        raise PermissionError(
            "Retention execution requires dedicated schema-owner maintenance credentials"
        )
    return str(actor[0]), str(actor[1])


def apply_retention(db: Session, organization_id: UUID, batch_size: int = 100) -> RetentionPreview:
    """One transaction owned by caller. Requires schema-owner maintenance credentials."""
    if not 1 <= batch_size <= 1000:
        raise ValueError("Batch size must be between 1 and 1000")
    operator = maintenance_actor(db)
    # Shared lock order with policy API prevents a legal-hold race.
    organization = db.scalar(
        select(Organization).where(Organization.id == organization_id).with_for_update()
    )
    if organization is None:
        raise ValueError("Organization does not exist")
    tenant_context(db, organization_id)
    policy = policy_output(db.get(RetentionPolicy, organization_id))
    at = datetime.now(UTC)
    if not policy.enabled or policy.legal_hold:
        return preview(db, organization_id, batch_size, at=at)
    selected = selections(db, organization_id, policy, at, batch_size, lock=True)
    # Fresh statements after root locks close races with concurrently committed children.
    refreshed = selections(db, organization_id, policy, at, batch_size)
    selected["runs"] = [id for id in selected["runs"] if id in set(refreshed["runs"])]
    selected["evaluation_runs"] = [
        id for id in selected["evaluation_runs"] if id in set(refreshed["evaluation_runs"])
    ]
    run_ids = selected["runs"]
    eval_ids = selected["evaluation_runs"]
    # Accounting and publication histories outlive shorter-lived runs. Preserve source IDs,
    # detach only relational links, and never discard a pending outbox intent.
    for model in (UsageEvent, OutboxEvent):
        if run_ids:
            db.execute(
                update(model)
                .where(model.organization_id == organization_id, model.run_id.in_(run_ids))
                .values(run_id=None)
            )
        if eval_ids:
            db.execute(
                update(model)
                .where(
                    model.organization_id == organization_id, model.evaluation_run_id.in_(eval_ids)
                )
                .values(evaluation_run_id=None)
            )
    if run_ids:
        db.execute(
            update(IdempotencyRecord)
            .where(
                IdempotencyRecord.organization_id == organization_id,
                IdempotencyRecord.run_id.in_(run_ids),
            )
            .values(run_id=None)
        )
    purges = {
        "usage_events": delete(UsageEvent).where(
            UsageEvent.organization_id == organization_id,
            UsageEvent.id.in_(selected["usage_events"]),
        ),
        "published_outbox": delete(OutboxEvent).where(
            OutboxEvent.organization_id == organization_id,
            OutboxEvent.id.in_(selected["published_outbox"]),
        ),
        "expired_idempotency": delete(IdempotencyRecord).where(
            IdempotencyRecord.organization_id == organization_id,
            IdempotencyRecord.id.in_(selected["expired_idempotency"]),
        ),
        "runs": delete(WorkflowRun).where(
            WorkflowRun.organization_id == organization_id, WorkflowRun.id.in_(selected["runs"])
        ),
        "evaluation_runs": delete(EvaluationRun).where(
            EvaluationRun.organization_id == organization_id,
            EvaluationRun.id.in_(selected["evaluation_runs"]),
        ),
    }
    for name, record in COLLABORATION_TABLES.items():
        purges[name] = delete(record).where(
            record.organization_id == organization_id, record.id.in_(selected[name])
        )
    for name, statement in purges.items():
        if selected[name]:
            db.execute(statement)
    if selected["audit_events"]:
        # No GUC can bypass the audit guard. ALTER holds a write-conflicting table lock
        # until commit, so other writers never see a disabled guard. Failure rolls back DDL.
        db.execute(
            text("ALTER TABLE identity_audit_logs DISABLE TRIGGER identity_audit_no_changes")
        )
        db.execute(
            delete(IdentityAudit).where(
                IdentityAudit.organization_id == organization_id,
                IdentityAudit.id.in_(selected["audit_events"]),
            )
        )
        db.execute(text("ALTER TABLE identity_audit_logs ENABLE TRIGGER identity_audit_no_changes"))
    # Receipts retain the deduplication key while their run exists, then follow outbox retention.
    expired_receipts = list(
        db.scalars(
            select(TriggerEvent.id)
            .where(
                TriggerEvent.organization_id == organization_id,
                TriggerEvent.created_at < at - timedelta(days=policy.outbox_days),
                ~exists().where(
                    WorkflowRun.organization_id == organization_id,
                    WorkflowRun.id == TriggerEvent.run_id,
                ),
            )
            .order_by(TriggerEvent.created_at, TriggerEvent.id)
            .limit(batch_size)
            .with_for_update(skip_locked=True)
        )
    )
    if expired_receipts:
        db.execute(
            delete(TriggerEvent).where(
                TriggerEvent.organization_id == organization_id,
                TriggerEvent.id.in_(expired_receipts),
            )
        )
    counts = RetentionCounts.model_validate({name: len(ids) for name, ids in selected.items()})
    db.add(
        IdentityAudit(
            organization_id=organization_id,
            actor_kind="database",
            actor_id=None,
            database_actor=operator[0],
            action="data.retention_applied",
            resource_id=organization_id,
            request_id=str(uuid4()),
            details={
                "database_session_user": operator[1],
                "policy_version": str(policy.version),
                "calculated_at": at.isoformat(),
                "run_days": str(policy.run_days),
                "evaluation_days": str(policy.evaluation_days),
                "usage_days": str(policy.usage_days),
                "audit_days": str(policy.audit_days),
                "outbox_days": str(policy.outbox_days),
                "trigger_events": str(len(expired_receipts)),
                **{name: str(len(ids)) for name, ids in selected.items()},
            },
        )
    )
    return RetentionPreview(
        policy_version=policy.version,
        enabled=True,
        legal_hold=False,
        batch_size=batch_size,
        calculated_at=at,
        eligible_up_to_batch=counts,
        mode="applied",
    )
