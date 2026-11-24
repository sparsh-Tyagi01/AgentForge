"""Manual admission, tenant-scoped run inspection and cooperative cancellation."""

import json
from datetime import timedelta
from uuid import UUID

from fastapi import APIRouter, HTTPException, Request
from pydantic import ValidationError
from sqlalchemy import func, select
from sqlalchemy.exc import DataError

from app.modules.identity.routes import IdempotencyKey, audit
from app.modules.nodes.runtime import value_guard
from app.modules.persistence.models import NodeRun, WorkflowRun, WorkflowVersion
from app.modules.runs.contracts import RUN_DONE, NodeSnapshot, RunDetail, RunSummary, StartRun
from app.modules.runs.json_limits import safe_database_object
from app.modules.runs.orchestrator import advance, database_now, lock_run
from app.modules.workflows.lifecycle_routes import (
    MUTATION,
    Editor,
    Reader,
    WorkflowJSONRoute,
    load_version,
    load_workflow,
    lookup_key,
    operation,
    save_key,
)
from app.modules.workflows.lifecycle_service import digest_payload, safe_json
from app.modules.workflows.registry import REGISTRY
from app.modules.workflows.routes import compile_for_actor
from app.modules.workflows.schemas import MAX_BODY_BYTES, WorkflowV1
from app.security.identity import DB, auth_settings

router = APIRouter(tags=["runs"], route_class=WorkflowJSONRoute, max_body_size=MAX_BODY_BYTES)
ORG_LIMIT = 64
WORKFLOW_LIMIT = 8


def snapshot(run: WorkflowRun) -> RunSummary:
    return RunSummary.model_validate(
        {field: getattr(run, field) for field in RunSummary.model_fields}
    )


@router.post(
    "/organizations/{organization_id}/workflows/{workflow_id}/runs",
    response_model=RunSummary,
    status_code=202,
    dependencies=MUTATION,
    operation_id="startWorkflowRun",
)
def start(
    workflow_id: UUID,
    body: StartRun,
    key: IdempotencyKey,
    access: Editor,
    db: DB,
    request: Request,
) -> RunSummary:
    workflow = load_workflow(db, access, workflow_id, lock=True)
    try:
        safe_json(body.event)
        value_guard({"event": body.event})
        if not safe_database_object(db, body.event):
            raise HTTPException(422)
    except (ValueError, RecursionError, DataError) as exc:
        raise HTTPException(422) from exc
    digest = digest_payload(body.model_dump(mode="json"))
    scope = operation("run", access, workflow_id)
    replay = lookup_key(db, access, scope, key, digest)
    if replay is not None:
        existing = db.scalar(
            select(WorkflowRun).where(
                WorkflowRun.organization_id == access.organization_id,
                WorkflowRun.workflow_id == workflow_id,
                WorkflowRun.id == replay,
            )
        )
        if existing is None:
            raise HTTPException(404)
        return snapshot(existing)
    if workflow.archived_at is not None:
        raise HTTPException(409)
    if body.version_id is None:
        version = db.scalar(
            select(WorkflowVersion)
            .where(
                WorkflowVersion.organization_id == access.organization_id,
                WorkflowVersion.workflow_id == workflow_id,
            )
            .order_by(WorkflowVersion.version_number.desc())
            .limit(1)
        )
        if version is None:
            raise HTTPException(409)
    else:
        version = load_version(db, access, workflow_id, body.version_id)
    try:
        graph = WorkflowV1.model_validate(version.graph_jsonb)
    except ValidationError as exc:
        raise HTTPException(422) from exc
    result = compile_for_actor(
        graph, access.organization_id, access.role, db, auth_settings(request)
    )
    plan = result.plan
    if plan is None:
        raise HTTPException(422)
    if next(node.type for node in plan.nodes if node.id == plan.entry_node) != "manual.trigger":
        raise HTTPException(422)
    if any(not REGISTRY[(node.type, node.version)].executable for node in plan.nodes):
        raise HTTPException(422)

    active = (
        select(func.count())
        .select_from(WorkflowRun)
        .where(
            WorkflowRun.organization_id == access.organization_id,
            WorkflowRun.status.not_in(RUN_DONE),
            WorkflowRun.plan_jsonb.is_not(None),
        )
    )
    if (db.scalar(active) or 0) >= ORG_LIMIT or (
        db.scalar(active.where(WorkflowRun.workflow_id == workflow_id)) or 0
    ) >= WORKFLOW_LIMIT:
        raise HTTPException(429)
    at = database_now(db)
    plan_data = plan.model_dump(mode="json")
    plan_data["canonical_json"] = ""  # immutable source already lives in the version row
    if len(json.dumps(plan_data)) > 1048576:
        raise HTTPException(422)
    run = WorkflowRun(
        organization_id=access.organization_id,
        workflow_id=workflow_id,
        workflow_version_id=version.id,
        inputs_jsonb=body.event,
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
    advance(db, run, at=at)
    save_key(db, access, scope, key, digest, run.id, run_id=run.id)
    audit(
        db,
        access.actor,
        "run.accepted",
        run.id,
        access.organization_id,
        {"workflow_id": str(workflow_id), "version_id": str(version.id)},
    )
    return snapshot(run)


@router.get(
    "/organizations/{organization_id}/runs/{run_id}",
    response_model=RunDetail,
    operation_id="readWorkflowRun",
)
def read(run_id: UUID, access: Reader, db: DB, include_outputs: bool = False) -> RunDetail:
    run = db.scalar(
        select(WorkflowRun)
        .where(
            WorkflowRun.organization_id == access.organization_id,
            WorkflowRun.id == run_id,
        )
        .with_for_update(read=True)
    )
    if run is None:
        raise HTTPException(404)
    nodes = db.scalars(
        select(NodeRun)
        .where(
            NodeRun.organization_id == access.organization_id,
            NodeRun.run_id == run_id,
        )
        .order_by(NodeRun.node_id)
        .limit(128)
    )
    return RunDetail(
        **snapshot(run).model_dump(),
        nodes=tuple(
            NodeSnapshot.model_validate(
                {
                    "node_id": node.node_id,
                    "status": node.status,
                    "attempt_id": node.current_attempt_id,
                    "outputs": node.outputs_jsonb if include_outputs else {},
                }
            )
            for node in nodes
        ),
    )


@router.post(
    "/organizations/{organization_id}/runs/{run_id}/cancel",
    response_model=RunSummary,
    status_code=202,
    dependencies=MUTATION,
    operation_id="cancelWorkflowRun",
)
def cancel(run_id: UUID, access: Editor, db: DB) -> RunSummary:
    run = lock_run(db, access.organization_id, run_id)
    if run is None:
        raise HTTPException(404)
    if access.role == "editor" and run.requested_by != access.actor.id:
        raise HTTPException(403)
    if run.plan_jsonb is None:
        raise HTTPException(409)
    if run.status not in RUN_DONE and run.cancel_requested_at is None:
        at = database_now(db)
        run.cancel_requested_at = at
        run.next_tick_at = at
        audit(db, access.actor, "run.cancel_requested", run.id, access.organization_id)
    return snapshot(run)
