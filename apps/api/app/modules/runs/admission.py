"""Shared admission for human requests and authenticated trigger deliveries."""

import json
from datetime import UTC, timedelta
from uuid import UUID, uuid4

from fastapi import HTTPException
from pydantic import ValidationError
from sqlalchemy import func, select, text
from sqlalchemy.exc import DataError
from sqlalchemy.orm import Session

from app.core.config import Settings
from app.core.observability import runtime
from app.modules.governance.quotas import RUN_ACTIVE, enforce
from app.modules.identity.models import IdentityAudit
from app.modules.identity.routes import audit
from app.modules.nodes.runtime import value_guard
from app.modules.persistence.models import (
    JsonObject,
    NodeRun,
    Trigger,
    Workflow,
    WorkflowRun,
    WorkflowVersion,
)
from app.modules.runs.json_limits import safe_database_object
from app.modules.runs.orchestrator import advance, database_now
from app.modules.workflows.lifecycle_routes import Access
from app.modules.workflows.lifecycle_service import safe_json
from app.modules.workflows.registry import REGISTRY
from app.modules.workflows.routes import compile_for_actor
from app.modules.workflows.schemas import CompiledWorkflow, WorkflowV1

WORKFLOW_LIMIT = 8


def validate_event(db: Session, event: JsonObject) -> None:
    try:
        safe_json(event)
        value_guard({"event": event})
        if not safe_database_object(db, event):
            raise HTTPException(422)
    except (ValueError, RecursionError, DataError) as exc:
        raise HTTPException(422) from exc


def execution_plan(
    db: Session, access: Access, settings: Settings, version: WorkflowVersion, entry_type: str
) -> CompiledWorkflow:
    try:
        graph = WorkflowV1.model_validate(version.graph_jsonb)
    except ValidationError as exc:
        raise HTTPException(422) from exc
    result = compile_for_actor(
        graph, access.organization_id, access.role, db, settings, actor_id=access.actor.id
    )
    plan = result.plan
    if plan is None:
        raise HTTPException(422)
    if next(node.type for node in plan.nodes if node.id == plan.entry_node) != entry_type:
        raise HTTPException(422)
    if any(not REGISTRY[(node.type, node.version)].executable for node in plan.nodes):
        raise HTTPException(422)

    return plan


def admit(
    db: Session,
    access: Access,
    settings: Settings,
    workflow: Workflow,
    version: WorkflowVersion,
    event: JsonObject,
    *,
    source_run_id: UUID | None = None,
    trigger: Trigger | None = None,
    entry_type: str = "manual.trigger",
    system_ingress: bool = False,
) -> WorkflowRun:
    plan = execution_plan(db, access, settings, version, entry_type)
    active = (
        select(func.count())
        .select_from(WorkflowRun)
        .where(
            WorkflowRun.organization_id == access.organization_id,
            WorkflowRun.status.in_(RUN_ACTIVE),
            WorkflowRun.plan_jsonb.is_not(None),
        )
    )
    at = database_now(db).astimezone(UTC)
    enforce(db, access.organization_id, "max_active_runs", at)
    enforce(db, access.organization_id, "max_daily_runs", at)
    if (db.scalar(active.where(WorkflowRun.workflow_id == workflow.id)) or 0) >= WORKFLOW_LIMIT:
        raise HTTPException(429)
    if (
        trigger is not None
        and (db.scalar(active.where(WorkflowRun.trigger_id == trigger.id)) or 0)
        >= trigger.max_active_runs
    ):
        raise HTTPException(429)
    plan_data = plan.model_dump(mode="json")
    plan_data["canonical_json"] = ""  # immutable source already lives in the version row
    if len(json.dumps(plan_data)) > 1048576:
        raise HTTPException(422)
    request_id = db.info.get("request_id")
    run = WorkflowRun(
        created_at=at,
        correlation_id=UUID(request_id) if isinstance(request_id, str) else uuid4(),
        organization_id=access.organization_id,
        workflow_id=workflow.id,
        workflow_version_id=version.id,
        trigger_id=trigger.id if trigger else None,
        inputs_jsonb=event,
        replayed_from_run_id=source_run_id,
        plan_jsonb=plan_data,
        requested_by=access.actor.id,
        deadline_at=at + timedelta(seconds=plan.limits.deadline_seconds),
        next_tick_at=at,
    )
    db.add(run)
    db.flush()
    db.add_all(
        [
            NodeRun(organization_id=access.organization_id, run_id=run.id, node_id=node.id)
            for node in plan.nodes
        ]
    )
    db.flush()
    with runtime.span(
        "workflow.admission",
        trace=run.correlation_id or run.id,
        root=not isinstance(request_id, str),
        ids={
            "run_id": run.id,
            "organization_id": run.organization_id,
            "workflow_version_id": run.workflow_version_id,
        },
    ):
        advance(db, run, at=at)
    details: dict[str, str | list[str] | None] = {
        "workflow_id": str(workflow.id),
        "version_id": str(version.id),
    }
    if trigger is not None:
        details["trigger_id"] = str(trigger.id)
    if system_ingress:
        db.add(
            IdentityAudit(
                organization_id=access.organization_id,
                actor_kind="database",
                database_actor=db.scalar(text("SELECT current_user")),
                action="run.accepted",
                resource_id=run.id,
                request_id=db.info.get("request_id"),
                details={**details, "run_as": str(access.actor.id), "ingress": entry_type},
            )
        )
    else:
        audit(db, access.actor, "run.accepted", run.id, access.organization_id, details)
    return run
