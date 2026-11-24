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
from app.modules.persistence.models import (
    JsonObject,
    NodeAttempt,
    NodeRun,
    RunDeadLetter,
    Workflow,
    WorkflowRun,
    WorkflowVersion,
)
from app.modules.runs.contracts import (
    RUN_DONE,
    AttemptRecovery,
    DeadLetterSummary,
    NodeSnapshot,
    RecoveryWarning,
    ReplayResult,
    ReplayRun,
    RunDetail,
    RunRecovery,
    RunSummary,
    StartRun,
)
from app.modules.runs.json_limits import safe_database_object
from app.modules.runs.orchestrator import MAX_CLAIMS, advance, database_now, lock_run, read_plan
from app.modules.workflows.lifecycle_routes import (
    MUTATION,
    Access,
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
from app.modules.workflows.schemas import MAX_BODY_BYTES, MAX_NODES, WorkflowV1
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
    run = admit(db, access, request, workflow, version, body.event)
    save_key(db, access, scope, key, digest, run.id, run_id=run.id)
    return snapshot(run)


def admit(
    db: DB,
    access: Access,
    request: Request,
    workflow: Workflow,
    version: WorkflowVersion,
    event: JsonObject,
    *,
    source_run_id: UUID | None = None,
) -> WorkflowRun:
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
        db.scalar(active.where(WorkflowRun.workflow_id == workflow.id)) or 0
    ) >= WORKFLOW_LIMIT:
        raise HTTPException(429)
    at = database_now(db)
    plan_data = plan.model_dump(mode="json")
    plan_data["canonical_json"] = ""  # immutable source already lives in the version row
    if len(json.dumps(plan_data)) > 1048576:
        raise HTTPException(422)
    run = WorkflowRun(
        organization_id=access.organization_id,
        workflow_id=workflow.id,
        workflow_version_id=version.id,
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
    advance(db, run, at=at)
    audit(
        db,
        access.actor,
        "run.accepted",
        run.id,
        access.organization_id,
        {"workflow_id": str(workflow.id), "version_id": str(version.id)},
    )
    return run


def read_run(db: DB, access: Access, run_id: UUID) -> WorkflowRun:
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
    return run


@router.get(
    "/organizations/{organization_id}/runs/{run_id}",
    response_model=RunDetail,
    operation_id="readWorkflowRun",
)
def read(run_id: UUID, access: Reader, db: DB, include_outputs: bool = False) -> RunDetail:
    run = read_run(db, access, run_id)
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


def warnings_for(db: DB, run: WorkflowRun) -> tuple[RecoveryWarning, ...]:
    warnings: list[RecoveryWarning] = []
    if run.plan_jsonb is not None and read_plan(run).capabilities:
        warnings.append("REPLAY_MAY_REPEAT_EXTERNAL_CALLS")
    if db.scalar(
        select(NodeAttempt.id)
        .where(
            NodeAttempt.organization_id == run.organization_id,
            NodeAttempt.run_id == run.id,
            NodeAttempt.external_outcome_unknown.is_(True),
        )
        .limit(1)
    ):
        warnings.append("EXTERNAL_OUTCOME_UNKNOWN")
    return tuple(warnings)


@router.get(
    "/organizations/{organization_id}/runs/{run_id}/recovery",
    response_model=RunRecovery,
    operation_id="readWorkflowRunRecovery",
)
def recovery(run_id: UUID, access: Reader, db: DB) -> RunRecovery:
    run = read_run(db, access, run_id)
    attempts = db.execute(
        select(NodeAttempt, NodeRun.node_id)
        .join(NodeRun, NodeRun.id == NodeAttempt.node_run_id)
        .where(
            NodeAttempt.organization_id == access.organization_id,
            NodeAttempt.run_id == run_id,
        )
        .order_by(NodeRun.node_id, NodeAttempt.attempt_no)
        .limit(MAX_NODES * MAX_CLAIMS)
    )
    letters = db.execute(
        select(RunDeadLetter, NodeRun.node_id)
        .join(NodeRun, NodeRun.id == RunDeadLetter.node_run_id)
        .where(
            RunDeadLetter.organization_id == access.organization_id,
            RunDeadLetter.run_id == run_id,
        )
        .order_by(RunDeadLetter.created_at, RunDeadLetter.id)
        .limit(MAX_NODES * 4)
    )
    return RunRecovery(
        run_id=run.id,
        replayed_from_run_id=run.replayed_from_run_id,
        warnings=warnings_for(db, run),
        attempts=tuple(
            AttemptRecovery.model_validate(
                {
                    **{
                        key: getattr(row, key)
                        for key in AttemptRecovery.model_fields
                        if key != "node_id"
                    },
                    "node_id": node_id,
                }
            )
            for row, node_id in attempts
        ),
        dead_letters=tuple(
            DeadLetterSummary.model_validate(
                {
                    **{
                        key: getattr(row, key)
                        for key in DeadLetterSummary.model_fields
                        if key != "node_id"
                    },
                    "node_id": node_id,
                }
            )
            for row, node_id in letters
        ),
    )


@router.post(
    "/organizations/{organization_id}/runs/{run_id}/replay",
    response_model=ReplayResult,
    status_code=202,
    dependencies=MUTATION,
    operation_id="replayWorkflowRun",
)
def replay_run(
    run_id: UUID,
    body: ReplayRun,
    key: IdempotencyKey,
    access: Editor,
    db: DB,
    request: Request,
) -> ReplayResult:
    source = read_run(db, access, run_id)
    if access.role == "editor" and source.requested_by != access.actor.id:
        raise HTTPException(403)
    if (
        source.plan_jsonb is None
        or source.status not in RUN_DONE
        or body.version_id != source.workflow_version_id
    ):
        raise HTTPException(409)
    warnings = warnings_for(db, source)
    if "REPLAY_MAY_REPEAT_EXTERNAL_CALLS" in warnings and not body.acknowledge_side_effects:
        raise HTTPException(409)
    if warnings and access.role not in {"admin", "owner"}:
        raise HTTPException(403)
    scope = operation("replay", access, run_id)
    digest = digest_payload(body.model_dump(mode="json"))
    existing = lookup_key(db, access, scope, key, digest)
    if existing is not None:
        return ReplayResult(
            run=snapshot(read_run(db, access, existing)), source_run_id=run_id, warnings=warnings
        )
    workflow = load_workflow(db, access, source.workflow_id, lock=True)
    if workflow.archived_at is not None:
        raise HTTPException(409)
    version = load_version(db, access, source.workflow_id, body.version_id)
    run = admit(db, access, request, workflow, version, source.inputs_jsonb, source_run_id=run_id)
    save_key(db, access, scope, key, digest, run.id, run_id=run.id)
    audit(
        db,
        access.actor,
        "run.replayed",
        run.id,
        access.organization_id,
        {"source_run_id": str(run_id), "version_id": str(version.id), "warnings": list(warnings)},
    )
    return ReplayResult(run=snapshot(run), source_run_id=run_id, warnings=warnings)
